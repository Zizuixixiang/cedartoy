"""Real HTTP/MCP handlers, disposable accounts and analytics. No game or socket."""
from datetime import datetime
import json
import os
import sqlite3
import subprocess
import unittest
from unittest.mock import patch

from tests_toy import test_kline_tea as fixture
from tests_toy.test_kline_tea import harness, server, stats, tea


DAY = 86400
BASE = int(datetime(2026, 1, 1, tzinfo=stats.BJ).timestamp())
RANGE = dict(start_date="2025-12-31", end_date="2026-01-02")


class Trends(unittest.TestCase):
    http = harness.JungleAuthorStats.call
    rpc = fixture.Integration.rpc

    def setUp(self):
        harness.JungleAuthorStats.setUp(self)
        root = self.db.parent
        self.stack.enter_context(patch.dict(os.environ, KLINE_TEA_MODE="review", KLINE_TEA_RUNTIME=str(root),
                                           KLINE_TEA_AUTHOR_USER_IDS="11,13", KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS="11,13"))
        self.stack.enter_context(patch.object(tea, "enabled", return_value=True))
        for name in ("_mcp_forced_announcement", "_feedback_unread_reminder", "_auto_migrate_legacy_account_saves",
                     "_duel_unread_request_reminder"):
            self.stack.enter_context(patch.object(server, name, return_value=None))
        self.stack.enter_context(patch.object(stats, "time")).time.return_value = BASE + 3*DAY
        with server._db_connect() as db:
            db.execute("INSERT INTO toy_users(id,username,is_ai) VALUES(15,'NoGrant',1)")
            row = db.execute("SELECT * FROM toy_users WHERE id=15").fetchone()
            self.tokens[15] = server._issue_initial_account_token_in_transaction(db, dict(row))
        self.file = root / "review" / "analytics.sqlite"
        self.file.parent.mkdir()
        with sqlite3.connect(self.file) as db:
            db.executescript("""
                CREATE TABLE usage(minute INTEGER,actor,role,cmd,feature,calls,bytes,active,mode,round_key);
                CREATE TABLE web_activity(day,actor,feature,first_minute,last_minute);
                CREATE TABLE rounds(key TEXT PRIMARY KEY, owner, mode, turns, started, advanced, days, done);
                CREATE TABLE feedback(key TEXT PRIMARY KEY, submitted INTEGER, body TEXT, owner TEXT, ref TEXT,
                                      revision INTEGER NOT NULL DEFAULT 0, closed INTEGER);
                CREATE TABLE feedback_actions(request TEXT PRIMARY KEY, ref TEXT, revision INTEGER, sent INTEGER,
                                              body TEXT, UNIQUE(ref,revision));
            """)
            db.executemany("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)", [
                (BASE-DAY-60,"old","human","web.move","",1,1,1,"sync",""),
                (BASE-60,"old","human","web.move","",1,50,1,"sync",""),
                (BASE-60,"bot","ai","game_move","",2,57,1,"sync","r"),
                (BASE-60,"bot","ai","game_wait","",1,10,0,"sync","r"),
                (BASE,"bot","ai","game_review","review",4,144,1,"independent","r"),
                (BASE,"bot","ai","player_profiles","",2,0,0,"unlinked",""),
                (BASE,"bad","ai","web.move","",99,999,1,"sync",""),
                (BASE+2*DAY,"outside","ai","game_move","",7,24,1,"sync","r")])
            db.executemany("INSERT INTO web_activity VALUES(0,?,?,?,?)", [
                ("old","review",BASE-60,BASE-60), ("new","",BASE,BASE+60), ("new","notes",BASE,BASE)])
            db.executemany("INSERT INTO rounds VALUES(?,'secret','sync',15,?,?,15,?)", [
                ("r",BASE-1,BASE,1), ("s",BASE-1,BASE+2*DAY,1), ("t",BASE,BASE,0)])
            db.executemany("INSERT INTO feedback(key,submitted,body,owner,ref) VALUES(?,?,?,?,?)",
                           [(str(i),BASE-i,str(i),"anonymous",f"{i:032x}") for i in range(13)])
            db.executemany("INSERT INTO feedback_actions VALUES(?,?,1,?,?)",
                           [(str(i),f"{i:032x}",BASE,"答复") for i in (0,1)])
            db.execute("UPDATE feedback SET closed=? WHERE key='0'", (BASE,))

    def trend(self, metric, query=RANGE, **kwargs):
        body = dict(query, trend=metric, **kwargs)
        code, web = self.http(stats.STATS, 11, body)
        self.assertEqual(code, 200, web)
        self.assertEqual(web, self.rpc("stats", body, path=True))
        self.assertNotIn("secret", str(web))
        self.assertNotIn("bot", str(web))
        self.assertEqual(set(web), {"trend","mode","start_date","end_date","series"})
        return web["series"]

    def test_daily_and_summary(self):
        self.assertEqual(self.trend("active"), {"human":[1,1,0],"ai":[1,1,0]})
        self.assertEqual(self.trend("first"), {"human":[0,1,0],"ai":[1,0,0]})
        self.assertEqual(self.trend("started"), {"started":[2,1,0]})
        self.assertEqual(self.trend("done"), {"done":[1,0,0]})
        self.assertEqual(self.trend("completion"), {"completion":["50.0%","0.0%",None]})
        self.assertEqual(self.trend("completion", end_date="2025-12-31"), {"completion":["0.0%"]})
        self.assertEqual(self.trend("calls"), {"calls":[3,6,0]})
        self.assertEqual(self.trend("bytes"), {"bytes":[67,144,0]})
        self.assertEqual(self.trend("bytes_per_call"), {"bytes_per_call":[22.3,24,None]})
        for mode, calls in (("sync",[3,0,0]), ("independent",[0,4,0]), ("human_solo",[0,0,0])):
            self.assertEqual(self.trend("calls", mode=mode)["calls"], calls)
            self.assertEqual(self.rpc("stats", dict(RANGE,mode=mode))["小机 MCP 通信（UTF-8）"][1][1], sum(calls))
        self.assertEqual(self.trend("bytes_per_call",mode="sync")["bytes_per_call"], [22.3,None,None])
        web = self.http(stats.STATS,11,RANGE)[1]
        self.assertEqual(web["summary"]["completion"],"33.3%")
        self.assertEqual(self.rpc("stats", RANGE), stats.mcp_report(web))
        self.assertNotIn("trend", web)
        self.assertNotIn("每日游玩", str(self.rpc("stats", RANGE)))
        self.assertEqual(self.http(stats.CSV,11,RANGE)[1], stats.csv_bytes(web))
        self.assertEqual(self.http(stats.CSV,11,dict(RANGE,trend="first"))[0], 400)

    def test_follow_across_collection_boundary(self):
        with sqlite3.connect(self.file) as db:
            db.executemany("INSERT INTO usage VALUES(?,?,?,?,?,3,90,1,?,?)", [
                (BASE-60, "legacy", "ai", "game_move", "", "sync", "old"),
                (BASE, "a", "ai", "game_move", "move_plain", "sync", "1"),
                (BASE, "b", "ai", "game_move", "move_plain", "sync", "2"),
                (BASE, "c", "ai", "game_state", "move_follow", "sync", "3"),
                (BASE, "d", "human", "web.move", "move_follow", "sync", "4"),
                (BASE+DAY, "a", "ai", "game_move", "move_follow", "agent_solo", "5"),
                (BASE+DAY, "a", "ai", "game_move", "move_follow", "sync", "6"),
                (BASE+DAY, "e", "ai", "game_move", "move_follow", "sync", "7"),
                (BASE+2*DAY, "b", "ai", "game_move", "move_follow", "sync", "8")])
        for start, end, count, rate in [
                ("2025-12-31", "2025-12-31", None, None),
                ("2026-01-01", "2026-01-01", 0, "0.0%"),
                ("2026-01-02", "2026-01-02", 2, "100.0%"),
                ("2025-12-31", "2026-01-02", 2, "66.7%")]:
            with self.subTest(start=start, end=end):
                query = dict(start_date=start, end_date=end, mode="human_solo")
                web = self.http(stats.STATS, 11, query)[1]
                self.assertEqual(web["communication"]["calls"], 0)
                features = web["tables"][4]
                self.assertEqual(features["rows"][-1], ["连续委托", count, rate])
                mcp = self.rpc("stats", query)
                row = ["连续委托", count if count is not None else "—", rate or "—"]
                self.assertEqual(mcp["功能使用情况"][-1], row)
                self.assertEqual(mcp["使用率口径"], features["note"])
                self.assertRegex(features["note"], "成功落子的小机.*上线.*活跃账号")
                export = self.http(stats.CSV, 11, query)[1].decode("utf-8-sig")
                self.assertIn(",".join(map(str, row)), export)
                self.assertIn(features["note"], export)

    def test_bounds_and_cost(self):
        for metric in stats.PLAY_TRENDS + stats.CALL_TRENDS:
            data = self.trend(metric, {"range":"30d"})
            self.assertTrue(all(len(line)==30 for line in data.values()))
        self.assertEqual(self.trend("started", {"range":"all"})["started"], [2,1,0,0,0])
        for params in ({"trend":[]},{"trend":"bogus"},{"trend":None},
                       dict(trend="active",start_date="0001-01-01",end_date="9999-12-31")):
            self.assertEqual(self.http(stats.STATS,11,params)[0],400)
            self.rpc("stats",params,ok=False)
        with stats.report_db(server) as db:
            statements = []
            db.set_trace_callback(statements.append)
            stats.daily_trend(db,"first","custom","all",BASE-364*DAY,BASE,BASE)
            self.assertLessEqual(len(statements),3)

    def book(self, status, page=1):
        query = dict(status=status,page=page)
        code, data = self.http(stats.FEEDBACK,11,query)
        self.assertEqual(code,200)
        self.assertEqual(data,self.rpc("feedback",query))
        self.assertNotIn("anonymous", str(data))
        return data

    def test_status_and_grants(self):
        self.assertEqual(self.book("all"), self.rpc("feedback"))
        self.assertEqual([x["body"] for x in self.book("pending",2)["items"]], ["12"])
        self.assertEqual([x["body"] for x in self.book("replied")["items"]], ["1"])
        self.assertEqual([x["body"] for x in self.book("closed")["items"]], ["0"])
        for status in (None, [], "open"):
            self.assertEqual(self.http(stats.FEEDBACK,11,dict(status=status))[0],400)
            self.rpc("feedback",dict(status=status),ok=False)
        self.rpc("my_feedback",dict(status="pending"),ok=False)
        self.assertNotIn("ref", self.http(stats.FEEDBACK,12,dict(status="pending"))[1]["items"][0])
        guide = self.rpc("get_guide")["guide"]
        self.assertIn("trend=active",guide)
        self.assertIn("status=all/pending/replied/closed",guide)
        with patch.dict(os.environ,KLINE_TEA_AUTHOR_USER_IDS="",KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS=""):
            for uid in (11,14):
                self.assertEqual(self.http(stats.STATS,uid,dict(trend="active"))[0],403)
                self.assertEqual(self.http(stats.FEEDBACK,uid,dict(status="closed"))[0],403)
            for uid in (13,15):
                for path in (True,False):
                    guide = self.rpc("get_guide",who=uid,path=path)["guide"]
                    for word in ('action="stats"', 'action="feedback"', 'feedback_reply', 'feedback_close', 'trend=', 'pending'):
                        self.assertNotIn(word, guide)
                    self.rpc("stats",dict(trend="active"),who=uid,path=path,ok=False)
                    self.rpc("feedback",dict(status="pending"),who=uid,path=path,ok=False)

    @unittest.skipUnless(os.getenv("KLINE_TEST_NODE"), "set KLINE_TEST_NODE to Node 22")
    def test_reply_close_and_last_page(self):
        def worker(request):
            self.assertEqual(request.url.path, "/feedback")
            script = """import {metrics} from './kline_tea/metrics.mjs';
                console.log(JSON.stringify(metrics(process.argv[1]).moderate(JSON.parse(process.argv[2]))));"""
            result = subprocess.check_output([os.environ["KLINE_TEST_NODE"],"--input-type=module","-e",script,
                                              str(self.file),json.dumps(json.loads(request.content)["mutation"])])
            return tea.httpx.Response(200,json=json.loads(result))

        self.stack.enter_context(patch.object(tea.httpx, "HTTPTransport", return_value=tea.httpx.MockTransport(worker)))
        item, = self.book("pending",2)["items"]
        reply = dict(action="reply",ref=item["ref"],revision=0,body="收到",client_id="reply")
        self.assertEqual(self.http(stats.FEEDBACK,12,reply)[0],403)
        self.assertEqual(self.http(stats.FEEDBACK,11,reply)[0],200)
        page = self.book("pending",2)
        self.assertEqual((page["page"], page["pages"],len(page["items"])),(1,1,10))
        self.assertEqual(len(self.book("replied")["items"]),2)
        self.rpc("feedback_close",dict(ref=item["ref"],revision=1,client_id="close"),path=True)
        self.assertEqual(len(self.book("replied")["items"]),1)
        closed = self.book("closed")["items"][-1]
        self.assertEqual(closed["replies"][0]["body"],"收到")
        self.assertNotIn("ref",closed)

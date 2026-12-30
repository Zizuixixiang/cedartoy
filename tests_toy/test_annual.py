"""Synthetic accounts, secrets, vendor snapshots, trusted day buckets and real transports."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from tests_toy.tarot_server_test_bootstrap import install_missing_optional_game_stubs
install_missing_optional_game_stubs()
import account_deletion
import announcements
import game_activity
import server
from cedar_backend import annual, annual_preview, operations_statistics as stats
from scripts import annual_reports as job, annual_records, annual_soup, annual_preview as preview_job
from scripts.operations_statistics import from_bj

END = from_bj("2027-01-01")
START = from_bj("2026-09-27 05:01:43")
LONG_NAME = "一只在雪地里慢慢散步的小熊🐻‍❄️" * 2


class AnnualTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = self.root = Path(temp.name)
        self.accounts, self.sessions, self.stats, self.key = [root/p for p in ("accounts.db", "sessions.db", "stats.db", "key")]
        self.key.write_bytes(os.urandom(32))
        self.key.chmod(0o600)
        letter_key = root/"letter-key"
        letter_key.write_bytes(os.urandom(32))
        letter_key.chmod(0o600)
        for p in (patch.dict(os.environ, DEEPTALK_SAVE_KEY_FILE=str(letter_key)),
                  patch.object(annual_preview, "ROOT", root/"preview"),
                  patch.object(annual_soup, "DEFAULT", root/"private/soup-2026.json"),
                  patch.object(server, "TURTLE_DB_PATH", self.accounts),
                  patch.object(server, "SESSIONS_DB_PATH", self.sessions),
                  patch.object(server, "TOY_SECRET", "temporary-annual-tests"),
                  patch.object(server, "_mcp_forced_announcement", lambda *_: ""),
                  patch.object(server, "_feedback_unread_reminder", lambda *_: ""),
                  patch.object(annual, "datetime", wraps=datetime)):
            p.start()
            self.addCleanup(p.stop)
        annual.datetime.now.return_value = datetime.fromtimestamp(END, stats.BJ)
        self.duel, self.tarot = root/"duel.db", root/"tarot.db"
        p = patch.object(annual_records.nowhere, "ROOT", root/"saves/nowhere")
        p.start()
        self.addCleanup(p.stop)
        for module in {m for m, _, _ in annual_records.RECORDS.values()}:
            p = patch.object(module, "SAVE_ROOT", root/"saves")
            p.start()
            self.addCleanup(p.stop)
        with sqlite3.connect(self.accounts) as db:
            db.executescript("""
                CREATE TABLE toy_users(id INTEGER PRIMARY KEY, username, is_ai INTEGER, created_at, deleted_at,
                    avatar_value, avatar_type DEFAULT 'emoji', last_active_at, ai_token_version DEFAULT 0,
                    deletion_requested_at_epoch, scheduled_delete_at_epoch);
                CREATE TABLE user_bindings(id INTEGER PRIMARY KEY,human_user_id,ai_user_id);
                INSERT INTO user_bindings VALUES(1,21,30),(2,21,40);
                CREATE TABLE account_deletion_jobs(job_id,user_id,status,completed_at_epoch,stats_json,
                    phase,lease_token,lease_expires_at_epoch);
            """)
            db.executemany("INSERT INTO toy_users(id,username,is_ai,created_at,deleted_at,avatar_value) VALUES(?,?,?,?,?,?)", [
                (2,"离开",0,"2025-12-31 23:59:00","2026-12-31 23:59:59","🦊"),
                (9,"先到的小机",1,"2025-12-31 23:59:59",None,"🐧"),
                (16,"空空",0,"2026-09-27 02:00:00",None,"🍎"),
                (21,LONG_NAME,0,"2026-09-27 02:00:00",None,"🐻‍❄️"),
                (30,"月亮🌙",1,"2026-09-27 02:00:00",None,"🌙"),
                (40,"星星✨",1,"2026-10-01 00:00:00",None,"⭐"),
                (60,"明年",0,"2027-01-01 00:00:00",None,"🍀")])
            self.tokens = {i:server._create_account_jwt(dict(id=i,username=n,is_ai=bool(ai)))
                           for i,n,ai in db.execute("SELECT id,username,is_ai FROM toy_users WHERE deleted_at IS NULL")}
        with sqlite3.connect(self.sessions) as src:
            game_activity.init_db(src)
            src.executescript("""CREATE TABLE test_results(player_id TEXT,game TEXT,completed_at REAL);
                CREATE TABLE eco_sessions(player_id TEXT PRIMARY KEY, user_id INTEGER, save_data TEXT, last_active TEXT);
                CREATE TABLE deeptalk_rounds(human_id,ai_id,sharing_mode);
                INSERT INTO deeptalk_rounds VALUES(21,0,'bound_shared');""")
            src.executemany("INSERT INTO test_results VALUES(?,?,?)", [
                ("21","mbti",START),("21:2","mbti",END-1),("21","love",END),("30","dnd",END-2)])
            events = [(START,"fishing"),(START+20,"fishing"),(START+100,"dt_couple50"),
                      (END-3*86400,"burger"),(END-86401,"fishing"),(END-86400,"burger"),
                      (END-4300,"duel"),(END-4800,"eco"),(END-1,"mbti"),(END,"leek")]
            src.executemany("INSERT INTO game_activity_events VALUES(?,?,?,?,?)",
                [(t,g,"21","human","play") for t,g in events]+[
                    (END-2,"garden_cat","30","ai","play"),(END-1,"eco","30","ai","play"),
                    (END-1,"travel","40","ai","play"),(END-1,"travel","21","ai","play")])
        for path, data, stamp in [
            ("fishing/21:2/fishing_save.json", {"encyclopedia":{"a":1,"b":2}}, END-1),
            ("fishing/30/fishing_save.json", {"stats":{"total_casts":450}}, END-1),
            ("burger/21/save.json", {"reputation":98}, END-1),
            ("burger/21:2/save.json", {"reputation":999}, END)]:
            p = root/"saves"/path
            p.parent.mkdir(parents=True)
            p.write_text(json.dumps(data))
            os.utime(p,(stamp,stamp))
        with sqlite3.connect(self.stats) as db:
            stats.initialize(db, self.key.read_bytes())
        self.collect(START, END-60)

    def collect(self, start, stop):
        with sqlite3.connect(self.stats) as db, sqlite3.connect(self.sessions) as src:
            stats.append_activity(db, src, start, stop, "fixture", self.key.read_bytes(), minute_since=stop)

    def generate(self, year=2026, now=END):
        return job.generate(self.accounts,self.sessions,self.stats,self.key,year,now=now,duel=self.duel,tarot=self.tarot)

    def publish(self):
        self.collect(END-60,END+60)
        self.generate(now=END+360)

    def web(self, uid, action, status=200, **params):
        handler = object.__new__(server.CedarToyHandler)
        payload = json.dumps(dict(action=action, **params)).encode()
        handler.headers = {"Content-Length":str(len(payload))}
        if uid:
            handler.headers["Authorization"] = "Bearer "+self.tokens[uid]
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        handler.send_response = lambda code,*_: setattr(handler,"code",code)
        headers = {}
        handler.send_header = lambda k,v: headers.update({k:v})
        handler.end_headers = lambda: None
        handler._handle_annual()
        self.assertEqual(handler.code,status,handler.wfile.getvalue())
        self.assertEqual(headers["Cache-Control"],"no-store")
        return json.loads(handler.wfile.getvalue())

    def mcp(self, uid, action, *, path=False, error=False, **params):
        token = self.tokens.get(uid)
        reply = server._handle_root_mcp({"jsonrpc":"2.0","id":1,"method":"tools/call",
            "params":{"name":"play","arguments":{"game":"annual","action":action,"player_id":"21","params":params}}},
            **({"path_token":token} if path else {"bearer_token":token}))["result"]
        self.assertEqual(reply["isError"],error,reply)
        text = reply["content"][0]["text"]
        return text if error else json.loads(text)

    def test_boundary_frozen_snapshot_and_delayed_collector(self):
        with self.assertRaises(ValueError):
            self.generate(now=END-1)
        self.assertIn("等待",self.generate())
        self.assertEqual(self.web(21,"years"),{"years":[],"pending":2026})
        first = self.web(21, "report")
        self.assertTrue(first["pending"])
        self.assertNotIn("games", first)
        self.assertEqual(first["profile"]["rank"], 3)
        self.web(21, "status", 409, year=2026)
        self.assertTrue(self.mcp(30, "report")["pending"])
        with sqlite3.connect(self.sessions) as db:
            db.execute("DELETE FROM test_results")
        self.publish()
        annual.datetime.now.return_value = datetime.fromtimestamp(END-1, stats.BJ)
        self.web(21,"report",425)
        self.mcp(30,"years",error=True)
        annual.datetime.now.return_value = datetime.fromtimestamp(END, stats.BJ)
        self.assertEqual(self.web(21,"years")["years"],[2026])
        self.assertEqual(self.web(60,"years")["years"],[])
        report = self.web(21,"report",user_id=30)
        p = report["profile"]
        self.assertEqual((p["rank"],p["category_rank"],p["tests"],p["days_here"]),(3,2,1,96))
        self.assertEqual(report["coverage"],[["2026-09-27 05:01:43","2027-01-01 00:00:00"]])
        self.assertEqual((report["active_days"],report["talk_days"]),(4,1))
        self.assertEqual(report["game_count"],5)
        self.assertEqual([g["id"] for g in report["games"]],["burger","tests","fishing","duel","eco"])
        self.assertIn("98",report["games"][0]["record"])
        self.assertIn("图鉴 2",report["games"][2]["record"])
        self.assertEqual(report["games"][2]["days"],2)
        self.assertEqual(report["title"],job.TITLES["burger"])
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE toy_users SET username='new' WHERE id=21")
        self.assertEqual(job.generate(self.accounts, None, None, None, 2026, now=END+86400), "已归档")
        self.assertEqual(self.web(21,"report"),report)
        self.assertEqual(self.web(16,"report")["games"],[])

    def listed(self, uid, *, path=False):
        token = self.tokens.get(uid)
        reply = server._handle_root_mcp({"jsonrpc":"2.0","id":1,"method":"tools/call",
            "params":{"name":"list_games","arguments":{}}},
            **({"path_token":token} if path else {"bearer_token":token}))["result"]
        self.assertFalse(reply["isError"])
        return "个人: annual·年度报告·CedarToy" in reply["content"][0]["text"].splitlines()

    def test_discovery_calendar_and_out_of_season_access(self):
        self.publish()
        for stamp in ("2026-12-31 23:59:59", "2027-01-01", "2027-01-15 23:59:59",
                      "2027-01-16", "2027-12-31 23:59:59", "2028-01-01", "2028-01-16"):
            with self.subTest(beijing=stamp):
                now = from_bj(stamp)
                annual.datetime.now.return_value = datetime.fromtimestamp(now, stats.BJ)
                self.assertEqual(self.listed(30), now >= END)
                self.assertEqual(self.listed(30, path=True), now >= END)
                self.assertEqual(self.listed(None), now >= END)
                guide = json.loads(server._tool_get_guide({"game":"account"}))["guide"]
                self.assertIn('play(game="annual",action="years")',guide)
        self.assertEqual(self.mcp(30,"years")["years"],[2026])
        report = self.mcp(30,"report",year=2026,path=True)
        args = dict(year=2026,pair=report["partners"][0]["pair"])
        self.assertEqual(self.web(21,"report",year=2026)["partners"][0]["pair"],args["pair"])
        self.mcp(30,"choose",favorite="eco",**args)
        self.assertTrue(self.web(21,"choose",favorite="eco",**args)["choice"]["same"])
        self.web(21,"submit",text="回看",revision=0,confirm=True,**args)
        self.assertNotIn("回看",str(self.mcp(30,"status",**args)))
        self.assertEqual(self.mcp(30,"submit",text="来信",revision=0,confirm=True,**args)["letter"]["peer_text"],"回看")
        self.mcp(40,"status",error=True,**args)
        self.web(30,"report",403)
        self.mcp(21,"report",error=True)

    def me(self, uid):
        handler = object.__new__(server.CedarToyHandler)
        handler.headers = {"Authorization":"Bearer "+self.tokens[uid]}
        response = {}
        handler._send_json = lambda result, **kw: response.update(result)
        with patch.object(server.avatar_appearances, "selected", return_value=None):
            handler._handle_api_me()
        self.assertEqual(response["user"]["id"], uid)
        return response

    def test_preview_entries_use_current_binding(self):
        self.main_games()
        self.prepare_preview()

        def mine(uid):
            return self.me(uid).get("annual_preview", False)

        self.assertTrue(mine(21))
        self.assertFalse(mine(16))
        self.assertFalse(mine(30))
        self.assertTrue(self.listed(30,path=True))
        self.assertFalse(self.listed(None))
        self.assertFalse(self.listed(40,path=True))
        self.assertFalse(self.listed(40))
        self.assertFalse(self.listed(21))
        self.build_preview(refresh=True,expand_bindings=True)
        self.assertTrue(self.listed(40))
        with sqlite3.connect(self.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE ai_user_id=30")
        self.assertFalse(self.listed(30))
        self.assertTrue(mine(21))
        self.assertTrue(self.listed(40,path=True))
        with sqlite3.connect(self.accounts) as db:
            db.execute("DELETE FROM user_bindings")
        self.assertFalse(mine(21))
        self.assertFalse(self.listed(40))
        self.web(21,"report",425)
        self.mcp(40,"report",error=True)

    def early(self, now=None, year=2026):
        return job.generate(self.accounts, self.sessions, self.stats, self.key, year,
                            now=now if now is not None else self.cutoff+30, early_2026=True,
                            duel=self.duel, tarot=self.tarot)

    def test_early_batch_cli_atomicity_and_pause(self):
        self.cutoff = END-60
        annual.datetime.now.return_value = datetime.fromtimestamp(END-30, stats.BJ)
        for now, year in ((END-61, 2026), (END, 2026), (END-30, 2027), (END-172801, 2026)):
            with self.assertRaises(ValueError):
                self.early(now, year)
        argv = ["annual_reports","--early-2026","--accounts",str(self.accounts),
                "--sessions",str(self.sessions),"--statistics",str(self.stats),"--key-file",str(self.key),
                "--duel",str(self.duel),"--tarot",str(self.tarot)]
        with (patch.object(job.time, "time", return_value=END-30), patch.object(os, "umask"),
              patch("sys.stderr", new_callable=io.StringIO), patch("sys.stdout", new_callable=io.StringIO)):
            for extra in (["--announce-2026"], ["--year", "2027"]):
                with patch("sys.argv",argv+extra), self.assertRaises(SystemExit):
                    job.main()
            with sqlite3.connect(self.accounts) as db:
                db.execute("ALTER TABLE user_bindings ADD COLUMN created_at TEXT")
                db.execute("ALTER TABLE toy_users ADD COLUMN is_admin DEFAULT 0")
                annual.install(db)
                db.execute("""CREATE TRIGGER fail_row BEFORE INSERT ON annual_reports
                              WHEN NEW.user_id=30 BEGIN SELECT RAISE(ABORT,'stop'); END""")
            with patch("sys.argv",argv), self.assertRaises(sqlite3.IntegrityError):
                job.main()
            with sqlite3.connect(self.accounts) as db:
                for table in ("annual_years", "annual_reports", "annual_early"):
                    self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0],0)
                db.execute("DROP TRIGGER fail_row")
            self.assertFalse(self.listed(30))
            self.web(21, "years", 425)
            self.assertNotIn("annual_open", self.me(21))
            with patch("sys.argv",argv), patch.object(announcements,"create_announcement",side_effect=AssertionError):
                job.main()
                with patch.object(job,"build_reports",side_effect=AssertionError):
                    job.main()
        self.assertTrue(self.listed(None))
        with sqlite3.connect(self.accounts) as db:
            self.assertEqual(db.execute("SELECT count(*),count(report) FROM annual_reports").fetchone(),(5,5))
            db.execute("UPDATE annual_early SET enabled=0")
        self.assertNotIn("annual_open", self.me(21))
        self.assertFalse(self.listed(30))
        self.web(21,"report",503)
        self.mcp(30,"report",error=True)

    def test_early_partial_december_and_unrevealed_entries(self):
        self.cutoff = from_bj("2026-12-30 12:05:00")
        annual.datetime.now.return_value = datetime.fromtimestamp(self.cutoff+30, stats.BJ)
        first = from_bj("2026-12-01")
        self.stats = self.root/"december.db"
        with sqlite3.connect(self.stats) as db:
            stats.initialize(db, self.key.read_bytes())
        with sqlite3.connect(self.sessions) as db:
            db.executemany("INSERT INTO game_activity_events VALUES(?,'eco','30','ai','play')",
                           [(first+d*stats.DAY,) for d in range(30)])
            db.execute("INSERT INTO game_activity_events VALUES(?,'kline_tea','30','ai','play')",(first,))
            db.execute("INSERT INTO game_activity_events VALUES(?,'travel','30','ai','play')",(self.cutoff,))
        self.collect(first,self.cutoff)
        self.early()
        a = self.mcp(30,"report")
        self.assertEqual(a["active_days"],30)
        self.assertEqual(a["streak_to"],"2026-12-30")
        self.assertEqual(a["game_count"],1)
        self.assertNotIn("差一点就全勤",str(a))
        self.assertNotIn("茶话会",str(a))
        args = dict(year=2026,pair=a["partners"][0]["pair"])
        self.mcp(30,"save",text="草稿",revision=0,**args)
        self.mcp(30,"submit",text="只寄一封",revision=1,confirm=True,**args)
        self.web(21,"choose",favorite="eco",**args)
        annual.datetime.now.return_value = datetime.fromtimestamp(END,stats.BJ)
        self.assertIn("等待",self.generate())
        self.web(21,"save",text="等待结算时写的",revision=0,**args)
        self.collect(self.cutoff,END)
        self.generate()
        status = self.web(21,"status",**args)
        self.assertFalse(status["choice"]["unlocked"])
        self.assertTrue(status["letter"]["peer_submitted"])
        self.assertEqual(status["letter"]["text"],"等待结算时写的")
        self.assertNotIn("只寄一封",str(status))
        self.assertTrue(self.mcp(30,"choose",favorite="eco",**args)["choice"]["same"])
        self.assertEqual(self.web(21,"submit",text="回信",revision=1,confirm=True,**args)
                         ["letter"]["peer_text"],"只寄一封")
        self.assertEqual(self.mcp(30,"report")["active_days"],31)

    def test_early_formal_preview_cutover_and_new_year(self):
        self.main_games()
        self.prepare_preview()
        old = dict(year=2026,pair=self.mcp(30,"report")["partners"][0]["pair"])
        self.mcp(30, "status", pair=old["pair"], error=True)
        self.mcp(30, "status", pair=old["pair"], year="2026", error=True)
        self.web(21,"submit",text="私测信",revision=0,confirm=True,**old)
        self.mcp(30,"choose",favorite="eco",**old)
        private = self.snapshot.read_bytes()
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE toy_users SET created_at='2026-12-30 23:59:00' WHERE id=16")
            db.execute("UPDATE toy_users SET created_at='2026-12-30 23:58:59' WHERE id=40")
        with sqlite3.connect(self.sessions) as db:
            db.executemany("INSERT INTO test_results VALUES(?,'dnd',?)",
                           [("21:4",self.cutoff-1),("30:5",self.cutoff-1)])
        self.assertIn("提前发布",self.early())
        stamp = "2026-12-30 23:59:00"
        with (patch.object(annual_preview, "config", side_effect=AssertionError),
              patch.object(job, "_activity", side_effect=AssertionError)):
            for uid in (21,16):
                me = self.me(uid)
                self.assertIs(me["annual_open"], True)
                self.assertNotIn("annual_preview",me)
            self.assertNotIn("annual_open",self.me(30))
            self.assertTrue(self.listed(40))
            self.assertTrue(self.listed(30,path=True))
            guide = json.loads(server._tool_get_guide({"game":"annual"}))
            self.assertEqual(guide["as_of"],stamp)
            self.assertIn("保留互动", guide["guide"])
            self.assertEqual(self.web(21,"years"),dict(years=[2026],pending=None,as_of=stamp))
            self.assertEqual(self.mcp(30,"years",path=True),self.web(21,"years"))
            self.assertEqual(self.web(16,"years")["years"],[])
            self.assertIn("元旦",self.web(16,"report",404)["error"])
            self.web(None,"report",401)
            self.web(30,"report",403)
            self.mcp(21,"report",error=True)
            for year in (2025, 2027, "2026", True):
                self.web(21,"report",404,year=year)
                self.mcp(30,"report",year=year,error=True)
            h = self.web(21,"report")
            a = self.mcp(30,"report",user_id=21)
            self.assertEqual(self.mcp(40,"report")["profile"]["days_here"],1)
            self.assertEqual([h["profile"][k] for k in ("rank","category_rank","days_here","tests")],
                             [2,1,95,2])
            self.assertEqual(h["coverage"][-1][1],stamp)
            self.assertEqual(a["profile"]["rank"],3)
            self.assertIn("截止",a["basis"])
            self.assertEqual(h["partners"][0]["badges"],a["partners"][0]["badges"])
            self.assertIn("另一个我",{b["name"] for b in h["partners"][0]["badges"] if b.get("gold")})
            self.assertIn("测试狂魔",{b["name"] for b in h["badges"] if b.get("gold")})
            args = dict(year=2026,pair=a["partners"][0]["pair"])
            self.assertNotEqual(args,old)
            self.web(21,"submit",403,text="旧页面",revision=1,confirm=True,**old)
            self.web(21,"choose",403,favorite="eco",preview=True,**args)
            self.mcp(30,"choose",error=True,favorite="eco",**old)
            self.assertIn("report.partners", self.mcp(30, "status", pair=old["pair"], error=True))
            self.mcp(40,"status",error=True,**args)
            state = self.web(21,"status",**args)
            self.assertEqual(state["letter"]["revision"],0)
            self.assertFalse(state["choice"]["peer_submitted"])
            options = self.mcp(30,"options")
            self.assertNotIn("kline_tea",str(options))
            self.assertEqual(options,self.web(21,"options"))
            for data in (h, a, state, options, self.mcp(30,"choose",favorite="eco",**args),
                         self.web(21,"choose",favorite="eco",**args),
                         self.web(21,"save",text="新稿",revision=0,**args),
                         self.web(21,"submit",text="新信",revision=1,confirm=True,**args),
                         self.mcp(30,"submit",text="回信",revision=0,confirm=True,**args)):
                self.assertEqual(data["as_of"],stamp)
                self.assertNotIn("preview",data)
                self.assertNotIn("预览",str(data))
        self.assertEqual(self.snapshot.read_bytes(),private)
        revealed = self.mcp(30,"status",**args)
        self.assertTrue(revealed["choice"]["same"])
        self.assertEqual(revealed["letter"]["peer_text"],"新信")
        with sqlite3.connect(self.accounts) as db:
            encrypted = db.execute("SELECT * FROM annual_entries ORDER BY kind,role").fetchall()
            db.execute("UPDATE toy_users SET username='元旦' WHERE id=21")
            db.execute("INSERT INTO toy_users(id,username,is_ai,created_at) VALUES(65,'年末',1,'2026-12-31 23:59:59')")
        self.assertEqual(self.early(),"已提前发布")
        before = self.web(21,"report")
        annual.datetime.now.return_value = datetime.fromtimestamp(END,stats.BJ)
        self.assertIn("等待",self.generate())
        self.assertEqual(self.web(21,"report"),before)
        self.assertEqual(self.mcp(30,"status",**args),revealed)
        self.assertEqual(self.web(16,"years")["pending"],2026)
        with sqlite3.connect(self.sessions) as db:
            db.execute("DELETE FROM test_results")
        self.collect(self.cutoff,END+60)
        with sqlite3.connect(self.accounts) as db:
            db.execute("""CREATE TRIGGER reject_final BEFORE UPDATE OF published ON annual_years
                          BEGIN SELECT RAISE(ABORT,'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.generate()
        self.assertEqual(self.web(21,"report"),before)
        with sqlite3.connect(self.accounts) as db:
            db.execute("DROP TRIGGER reject_final")
        self.assertEqual(self.generate(),"归档完成")
        self.assertEqual(self.generate(),"已归档")
        self.assertNotIn("annual_open",self.me(21))
        self.assertNotIn("as_of",json.loads(server._tool_get_guide({"game":"annual"})))
        self.assertEqual(self.web(16,"years"),dict(years=[2026],pending=None))
        final = self.web(21,"report")
        self.assertNotIn("as_of",final)
        self.assertEqual([final["profile"][k] for k in ("name","days_here","tests")],["元旦",96,3])
        self.assertGreater(final["active_days"],before["active_days"])
        self.assertEqual(final["partners"][0]["pair"],args["pair"])
        revealed.pop("as_of")
        self.assertEqual(self.mcp(30,"status",**args),revealed)
        self.assertIn("默契百分百",str(self.mcp(30,"report")))
        with sqlite3.connect(self.accounts) as db:
            self.assertEqual(db.execute("SELECT * FROM annual_entries ORDER BY kind,role").fetchall(),encrypted)
            self.assertEqual(db.execute("SELECT count(*) FROM annual_final_profiles").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT user_id FROM annual_reports WHERE user_id>=60").fetchall(),[(65,)])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_early_purge_and_preexisting_announcement(self):
        self.cutoff = END-60
        annual.datetime.now.return_value = datetime.fromtimestamp(END-30,stats.BJ)
        self.early()
        args = dict(year=2026,pair=self.mcp(30,"report")["partners"][0]["pair"])
        self.web(21,"choose",favorite="eco",**args)
        with patch.object(announcements, "datetime", wraps=datetime) as clock:
            clock.now.return_value = annual.datetime.now.return_value
            announcements.create_announcement("annual_2026_20270101","notice","提前开啦","原文","all",
                pinned_until="2027-01-16 00:00:00",if_absent=True,db_path=self.sessions)
        annual.datetime.now.return_value = datetime.fromtimestamp(END,stats.BJ)
        self.assertIn("等待",self.generate())
        with sqlite3.connect(self.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE id=1")
            self.assertEqual(db.execute("SELECT count(*) FROM annual_entries").fetchone()[0],0)
            db.execute("UPDATE toy_users SET deletion_requested_at_epoch=1,scheduled_delete_at_epoch=2 WHERE id=30")
            db.execute("INSERT INTO account_deletion_jobs(job_id,user_id,lease_token) VALUES('job',30,'lease')")
        self.web(21,"status",403,**args)
        self.mcp(30,"report",error=True)
        account_deletion._purge_main_private(self.accounts,"job",30,["30"],END+1,"lease")
        self.collect(END-60,END)
        with patch.object(job,"datetime",wraps=datetime) as clock:
            clock.now.return_value = annual.datetime.now.return_value
            self.assertEqual(job.announce_2026(self.accounts,self.sessions),"等待正式归档")
            self.assertEqual(self.generate(),"归档完成")
            self.assertIn("跳过",job.announce_2026(self.accounts,self.sessions))
        self.assertNotIn(30,self.archived())
        with sqlite3.connect(self.sessions) as db:
            self.assertEqual(db.execute("SELECT title,content,created_at,pinned_until FROM announcements").fetchall(),
                             [("提前开啦","原文","2026-12-31 23:59:30","2027-01-16 00:00:00")])

    def test_annual_notice_is_once_only_and_pin_expires(self):
        def post():
            return job.announce_2026(self.accounts,self.sessions)

        with (patch.object(announcements,"DB_PATH",self.sessions),
              patch.object(job,"datetime",wraps=datetime) as clock,
              patch.object(announcements,"datetime",wraps=datetime) as delivery):
            def at(stamp):
                clock.now.return_value = delivery.now.return_value = datetime.fromtimestamp(stamp,stats.BJ)
            at(END-1)
            self.assertEqual(post(),"不在公告发布期")
            at(END)
            self.assertEqual(self.generate(),"等待统计覆盖至年末")
            self.assertEqual(post(),"等待正式归档")
            self.publish()
            at(END+360)
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(lambda _: post(), range(3)))
            self.assertEqual(results.count("已发布年报公告"),1)
            with sqlite3.connect(self.sessions) as db:
                row, = db.execute("""SELECT id,type,title,content,created_at,pinned_until,expires_at,
                                    force_mcp_push,target_game,target_identity FROM announcements""")
            self.assertEqual(row,("annual_2026_20270101","notice","2026 年度报告",
                "从「我的」打开年度报告，回顾这一年的足迹。和搭档互选最爱、互寄新年寄语，双方提交后分别揭晓。1 月 16 日起可在「历史 → 我」底部回看。",
                "2027-01-01 00:06:00","2027-01-16 00:00:00",None,0,"all",None))
            at(END+15*86400-1)
            self.assertIn("跳过",post())
            for i in range(3):
                announcements.create_announcement(str(i),"notice","新消息"+str(i),"合成消息","all")
            self.assertEqual(server._web_announcements(self.tokens[21])["announcements"][0]["id"],row[0])
            self.assertFalse(announcements.check_forced_mcp_announcements("30"))
            self.assertIn(row[2],announcements.check_announcements("30","eco"))
            self.assertIn("跳过",post())
            self.assertFalse(announcements.check_announcements("30","eco"))
            at(END+15*86400)
            self.assertEqual(post(),"不在公告发布期")
            items = server._web_announcements(self.tokens[21])["announcements"]
            self.assertEqual((len(items),items[-1]["id"],items[-1]["created_at"]),(4,row[0],row[4]))
            self.assertNotIn(row[2],announcements.check_announcements("40","eco"))
            at(from_bj("2028-01-01"))
            self.assertEqual(post(),"不在公告发布期")

    def test_annual_notice_conflicts_and_archive_independence(self):
        argv = ["annual_reports","--announce-2026","--year","2026","--accounts",str(self.accounts),
                "--sessions",str(self.sessions),"--statistics",str(self.stats),"--key-file",str(self.key),
                "--duel",str(self.duel),"--tarot",str(self.tarot)]
        self.collect(END-60,END)
        with (patch.object(job,"datetime",wraps=datetime) as clock, patch.object(job.time,"time",return_value=END+360),
              patch("sys.argv",argv), patch("sys.stdout",new_callable=io.StringIO), patch.object(os,"umask")):
            clock.now.return_value = datetime.fromtimestamp(END+360,stats.BJ)
            with patch.object(announcements,"create_announcement",side_effect=sqlite3.OperationalError), self.assertLogs():
                job.main()
            self.assertEqual(self.web(21,"report")["year"],2026)
            for i,(key,title) in enumerate((("other","2026 年度报告"),("annual_2026_20270101","原公告"))):
                db_path = self.root/f"conflict{i}.db"
                with patch.object(announcements,"DB_PATH",db_path):
                    announcements.create_announcement(key,"notice",title,"保留原文","all")
                self.assertIn("跳过",job.announce_2026(self.accounts,db_path))
                with sqlite3.connect(db_path) as db:
                    self.assertEqual(db.execute("SELECT id,title,content,pinned_until FROM announcements").fetchall(),
                                     [(key,title,"保留原文",None)])
            job.main()
            job.main()
            with sqlite3.connect(self.sessions) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM announcements").fetchone()[0],1)

    def test_real_tokens_isolation_discovery_and_choice(self):
        self.publish()
        self.assertIn("个人: annual·年度报告·CedarToy",server._tool_list_games().splitlines())
        guide = server._tool_get_guide({"game":"annual"})
        for term in ("前五","year","pair","options","favorite","text","revision","confirm=true","不可改","揭晓"):
            self.assertIn(term,guide)
        self.web(None,"report",401)
        self.web(30,"report",403)
        self.mcp(21,"report",error=True)
        self.mcp(None,"report",error=True)
        report = self.mcp(30,"report",path=True,user_id=21)
        self.assertEqual(report["profile"]["name"],"月亮🌙")
        self.assertNotIn("talk_days",report)
        self.assertNotIn("talk_days",report["highlights"]["mind"])
        self.assertEqual(len(report["games"]),3)
        self.assertEqual(self.mcp(30,"years")["years"],[2026])
        args = dict(pair=report["partners"][0]["pair"],year=2026)
        self.web(16,"status",403,**args)
        self.mcp(40,"status",error=True,**args)
        self.mcp(30,"choose",favorite="attribute",error=True,**args)
        self.web(21,"choose",favorite="eco",**args)
        self.assertNotIn("eco",json.dumps(self.mcp(30,"status",**args)))
        self.assertTrue(self.mcp(30,"choose",favorite="eco",**args)["choice"]["same"])
        self.web(21,"choose",409,favorite="burger",**args)
        self.assertFalse(self.web(21,"status",**args)["letter"]["unlocked"])
        self.assertNotIn("peer_favorite",self.mcp(40,"report")["partners"][0])

    def test_mcp_early_interaction_year_and_immediate_reveal(self):
        self.cutoff = END-60
        annual.datetime.now.return_value = datetime.fromtimestamp(END-30, stats.BJ)
        self.early()
        for uid, path, year in ((30, False, {}), (40, True, {"year": "2026"})):
            with self.subTest(uid=uid):
                report = self.mcp(uid, "report", path=path)
                pair = report["partners"][0]["pair"]
                args = dict(pair=pair, path=path, **year)
                web = dict(pair=pair, year=report["year"])
                self.web(21, "status", 404, pair=pair, **year)
                self.assertIn("report.year", self.mcp(uid, "save", pair=pair, path=path, year="2027",
                                                      text="错年", revision=0, error=True))
                self.web(21, "choose", favorite="eco", **web)
                self.web(21, "submit", text="来信", revision=0, confirm=True, **web)
                state = self.mcp(uid, "status", **args)
                self.assertEqual(state["as_of"], report["as_of"])
                self.assertNotIn("peer_text", state["letter"])
                self.assertNotIn("peer_favorite", state["choice"])
                self.assertTrue(self.mcp(uid, "choose", favorite="eco", **args)["choice"]["same"])
                draft = self.mcp(uid, "save", text="草稿", revision=0, **args)["letter"]
                self.assertEqual(draft["revision"], 1)
                self.mcp(uid, "submit", error=True, text="回信", revision=0, confirm=True, **args)
                self.mcp(uid, "submit", error=True, text="回信", revision=1, **args)
                self.assertEqual(self.mcp(uid, "status", **args)["letter"], draft)
                send = dict(args, text="回信", revision=1, confirm=True)
                result = self.mcp(uid, "submit", **send)
                self.assertEqual(result["letter"]["peer_text"], "来信")
                self.assertEqual(self.web(21, "status", **web)["letter"]["peer_text"], "回信")
                self.assertEqual(self.mcp(uid, "submit", **send), result)
                self.assertEqual(result["letter"]["revision"], 2)

    def test_mcp_archived_interaction_uses_pair_year(self):
        self.publish()
        old = self.mcp(30, "report")["partners"][0]["pair"]
        next_end = from_bj("2028-01-01")
        self.collect(next_end-60, next_end)
        self.generate(2027, next_end)
        annual.datetime.now.return_value = datetime.fromtimestamp(next_end, stats.BJ)
        latest = self.mcp(30, "report", path=True)["partners"][0]["pair"]
        self.assertNotEqual(old, latest)
        for year in (2027, "2027"):
            self.mcp(30, "choose", pair=old, year=year, favorite="burger", error=True)
        self.mcp(30, "choose", path=True, pair=old, favorite="eco")
        self.mcp(30, "save", pair=old, year="2026", text="草稿", revision=0)
        self.mcp(30, "submit", path=True, pair=old, text="旧年", revision=1, confirm=True)
        self.assertEqual(self.web(21, "submit", pair=old, year=2026, text="回信", revision=0,
                                  confirm=True)["letter"]["peer_text"], "旧年")
        state = self.mcp(30, "status", pair=old, year="2026")
        self.assertEqual(state["letter"]["peer_text"], "回信")
        self.assertEqual(state, self.mcp(30, "status", path=True, pair=old))
        fresh = self.mcp(30, "status", pair=latest)
        self.assertFalse(fresh["choice"]["submitted"])
        self.assertEqual(fresh["letter"]["revision"], 0)

    def test_mcp_interaction_invalid_year_or_pair_is_private_and_read_only(self):
        self.publish()
        pair = self.mcp(30, "report")["partners"][0]["pair"]
        other = self.mcp(40, "report")["partners"][0]["pair"]
        self.web(21, "submit", pair=pair, year=2026, text="私信", revision=0, confirm=True)

        def snapshot():
            with sqlite3.connect(self.accounts) as db:
                return (db.execute("SELECT * FROM annual_pairs ORDER BY pair").fetchall(),
                        db.execute("SELECT * FROM annual_entries ORDER BY pair,kind,role").fetchall())

        def reject(**params):
            return self.mcp(30, "submit", error=True, text="误寄", revision=0, confirm=True, **params)

        before = snapshot()
        hint = reject()
        for field in ("params", "report.year", "report.partners", "pair"):
            self.assertIn(field, hint)
        for year in (None, True, 2026.0, 2025, "2027", " 2026", "2026\n", "２０２６",
                     "02026", "+2026", "2026.0", "", [], {}):
            with self.subTest(year=year):
                self.assertEqual(reject(pair=pair, year=year), hint)
        for bad in (other, "preview-old", "unknown", "", None, 1, [], {}):
            self.assertEqual(reject(pair=bad, path=True, ai_id=40), hint)
        self.assertEqual(reject(pair=pair, preview=False), hint)
        self.assertEqual(snapshot(), before)
        with sqlite3.connect(self.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE id=1")
            db.execute("INSERT INTO user_bindings VALUES(1,21,30)")
        fresh = self.mcp(30, "report")["partners"][0]["pair"]
        before = snapshot()
        self.assertEqual(reject(pair=pair), hint)
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE annual_reports SET report=NULL WHERE user_id=30")
        self.assertEqual(reject(pair=fresh), hint)
        with sqlite3.connect(self.accounts) as db:
            db.execute("DELETE FROM annual_reports WHERE user_id=30")
        self.assertEqual(reject(pair=fresh, year="2026"), hint)
        self.assertEqual(snapshot(), before)

    def test_letters_revisions_retry_and_rebinding(self):
        self.publish()
        report = self.web(21,"report")
        a,b = [dict(pair=p["pair"],year=2026) for p in report["partners"]]
        for bad in ("  \n","\u200b","字"*201, None, 1):
            self.web(21,"save",400,revision=0,text=bad,**a)
        self.web(21,"save",revision=0,text="私稿",**a)
        self.assertNotIn("私稿",str(self.mcp(30,"status",**a)))
        self.web(21,"submit",409,revision=0,text="旧稿",confirm=True,**a)
        self.web(21,"submit",revision=1,text="先写",confirm=True,**a)
        self.web(21,"submit",revision=2,text="改好啦",confirm=True,**a)
        self.assertNotIn("改好啦",str(self.mcp(30,"status",**a)))
        self.assertNotIn("改好啦",str(self.web(21,"status",**b)))
        self.assertEqual(self.mcp(30,"submit",revision=0,text="🌟"*200,confirm=True,**a)["letter"]["peer_text"],"改好啦")
        self.assertEqual(self.web(21,"submit",revision=2,text="改好啦",confirm=True,**a)["letter"]["peer_text"],"🌟"*200)
        self.web(21,"submit",409,revision=3,text="不能再改",confirm=True,**a)
        self.assertFalse(self.web(21,"status",**a)["choice"]["unlocked"])
        with sqlite3.connect(self.accounts) as db:
            for value, in db.execute("SELECT content FROM annual_entries"):
                self.assertTrue(value.startswith("dtenc:v1:"))
            db.execute("DELETE FROM user_bindings WHERE id=1")
            db.execute("INSERT INTO user_bindings VALUES(1,21,30)")
        self.mcp(30,"status",error=True,**a)
        self.web(21,"status",403,**a)
        again = self.web(21,"report")
        self.assertNotEqual(again["partners"][0]["pair"], a["pair"])
        self.assertEqual(again["games"],report["games"])

    def test_concurrent_submissions_and_key_failure(self):
        self.publish()
        args = dict(year=2026,pair=self.mcp(30,"report")["partners"][0]["pair"],revision=0,confirm=True)
        with ThreadPoolExecutor(4) as pool:
            futures = [pool.submit(self.mcp,30,"submit",text="机器先写",**args) for _ in range(4)]
            for f in futures:
                self.assertEqual(f.result()["letter"]["revision"],1)
        self.assertNotIn("机器先写",str(self.web(21,"status",**args)))
        with patch.dict(os.environ, DEEPTALK_SAVE_KEY_FILE="missing"):
            self.web(21,"submit",503,text="失效",**args)
        self.assertEqual(self.web(21,"submit",text="人类后写",**args)["letter"]["peer_text"],"机器先写")
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE annual_entries SET content='broken' WHERE role='human'")
        self.web(21,"status",503,**args)
        self.mcp(30,"status",error=True,**args)

    def test_years_and_deletion(self):
        self.publish()
        args = dict(year=2026,pair=self.mcp(30,"report")["partners"][0]["pair"])
        self.mcp(30,"submit",text="密封",confirm=True,revision=0,**args)
        next_end = from_bj("2028-01-01")
        self.collect(next_end-60,next_end)
        self.generate(2027,next_end)
        self.web(21,"report",404,year=2027)
        annual.datetime.now.return_value = datetime.fromtimestamp(next_end,stats.BJ)
        self.assertEqual(self.web(21,"years")["years"],[2027,2026])
        self.web(21,"status",403,pair=args["pair"],year=2027)
        self.assertNotIn("密封",str(self.mcp(30,"report",year=2027)))
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE toy_users SET deletion_requested_at_epoch=1,scheduled_delete_at_epoch=2 WHERE id=30")
            db.execute("INSERT INTO account_deletion_jobs(job_id,user_id,lease_token) VALUES('job',30,'lease')")
        self.web(21,"status",403,**args)
        self.mcp(30,"report",error=True)
        account_deletion._purge_main_private(self.accounts,"job",30,["30"],next_end,"lease")
        with sqlite3.connect(self.accounts) as db:
            for table, pred in (("annual_reports","user_id=30"),("annual_pairs","ai_id=30"),("annual_entries","1")):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table} WHERE {pred}").fetchone()[0],0)

    def test_mcp_http_path_precedence_and_private_headers(self):
        self.publish()
        for url, bearer in (("/mcp",30),("/"+self.tokens[30],40)):
            handler = object.__new__(server.CedarToyHandler)
            handler.path, handler.client_address = url, ("127.0.0.1", 12345)
            payload = json.dumps({"jsonrpc":"2.0","method":"tools/call","id":3,"params":{
                "name":"play","arguments":{"game":"annual","action":"report","player_id":"21",
                                            "params":{"year":2026,"user_id":21}}}}).encode()
            handler.headers = {"Content-Length":str(len(payload)), "Authorization":"Bearer "+self.tokens[bearer]}
            handler.rfile, handler.wfile = io.BytesIO(payload), io.BytesIO()
            headers = {}
            handler.send_response = lambda code,*_: self.assertEqual(code,200)
            handler.send_header = lambda k,v: headers.update({k:v})
            handler.end_headers = lambda: None
            handler.do_POST()
            self.assertEqual(headers["Cache-Control"],"no-store")
            data = json.loads(handler.wfile.getvalue())["result"]
            self.assertEqual(json.loads(data["content"][0]["text"])["profile"]["name"],"月亮🌙")

    def test_mismatched_key_gap_and_repeated_freeze(self):
        key = self.key.read_bytes()
        self.key.write_bytes(os.urandom(32))
        with self.assertRaises(ValueError):
            self.generate()
        self.key.write_bytes(key)
        self.collect(END-30, END)
        self.generate()
        report = self.web(21,"report")
        self.assertEqual(len(report["coverage"]),2)
        self.assertIn("缺段",self.mcp(30,"report")["basis"])
        self.assertNotIn("key_tag",str(report))
        self.assertNotIn("identity",str(report))
        self.assertNotIn("ai_set",str(report))
        self.collect(END-60,END-30)
        self.generate()
        self.assertEqual(report,self.web(21,"report"))
        with sqlite3.connect(self.accounts) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_competing_edits_second_sender_and_actual_rebind(self):
        self.publish()
        args = dict(year=2026,pair=self.mcp(30,"report")["partners"][0]["pair"])
        self.mcp(30,"choose",favorite="garden_cat",**args)
        self.assertNotIn("花园",str(self.web(21,"status",**args)))
        choice = self.web(21,"choose",favorite="burger",**args)["choice"]
        self.assertFalse(choice["same"])
        self.assertEqual(choice["peer_favorite"],"花园与猫咪")
        self.mcp(30,"submit",revision=0,text="原文",confirm=True,**args)
        def revise(t):
            try:
                return annual.execute(dict(id=30,is_ai=True), "submit",
                    dict(args,revision=1,text=t,confirm=True),web=False,db_connect=server._db_connect)
            except annual.Error as exc:
                return exc.status
        with ThreadPoolExecutor(3) as pool:
            futures = [pool.submit(revise,t) for t in ("甲稿","乙稿")]
            answer = pool.submit(self.web,21,"submit",revision=0,text="人类",confirm=True,**args)
            results = [f.result() for f in futures]
            self.assertIn(409,results)
            revealed = answer.result()["letter"]["peer_text"]
        self.assertIn(revealed,("原文","甲稿","乙稿"))
        self.assertEqual(self.mcp(30,"status",**args)["letter"]["text"],revealed)
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE user_bindings SET human_user_id=16 WHERE id=1")
        self.web(21,"status",403,**args)
        self.mcp(30,"status",error=True,**args)
        new = self.web(16,"report")["partners"][0]
        fresh = self.mcp(30,"status",year=2026,pair=new["pair"])
        self.assertFalse(fresh["choice"]["submitted"])
        self.assertEqual(fresh["letter"]["text"],"")

    def save_file(self, name, state, stamp=END-1):
        path = self.root/"saves"/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state))
        os.utime(path, (stamp, stamp))
        return path

    def main_games(self):
        # Real daily collector with duplicate actions, a legacy alias, and a gap.
        self.stats = self.root/"main-games.db"
        with sqlite3.connect(self.stats) as db:
            stats.initialize(db, self.key.read_bytes())
        with sqlite3.connect(self.accounts) as db:
            db.execute("INSERT INTO user_bindings VALUES(3,21,9)")
        with sqlite3.connect(self.sessions) as db:
            db.executemany("INSERT INTO game_activity_events VALUES(?,?,'21','human','play')", [
                (END-i*86400+100, g) for g, days in [
                    ("garden_cat", [1,2,3,4,6,6]), ("eco", [1,2,3,4]), ("duel", [1,2,3]),
                    ("soup", [1]), ("turtle_soup", [1]), ("internal_unused_game", [1])]
                for i in days])
            db.executemany("INSERT INTO eco_sessions VALUES(?,?,?,?)", [
                ("30:2", 30, '{"turn":81,"populations":{"a":1,"b":2,"c":0}}', "2026-12-31 23:59:59"),
                ("30:3", 30, '{"turn":999,"populations":{"a":2,"b":2,"c":2}}', "2027-01-01 00:00:00"),
                ("30:4", 40, '{"turn":999}', "2026-12-31 23:59:59"),
                ("30", None, 'bad', "2026-12-31 23:59:59"),
                ("21", 21, '{"turn":999}', "2026-12-31 23:59:59")])
        self.save_file("garden_cat/30/state.json", {"encyclopedia": ["a","b","c"],"money":999})
        self.save_file("garden_cat/21/state.json", {"encyclopedia": ["x"]*77})
        with sqlite3.connect(self.duel) as db:
            db.executescript("""
                CREATE TABLE rooms(room_id TEXT PRIMARY KEY,status,terminal_reason,terminal_at,
                    winner_player_id TEXT,result_json TEXT);
                CREATE TABLE room_participants(room_id,player_id TEXT,role,participant_kind,join_status,
                    PRIMARY KEY(room_id,player_id));
                CREATE TABLE achievement_matches(room_id TEXT PRIMARY KEY,normal_outcome,terminal_reason,terminal_at);
                CREATE TABLE achievement_match_participants(room_id,player_id TEXT,subject_type,subject_id TEXT,
                    participant_kind,outcome);
                INSERT INTO rooms VALUES
                 ('A','finished','game_result','2026-12-31T15:59:59+00:00',NULL,'{"winning_player_ids":["21","30"]}'),
                 ('B','finished','game_result','2026-12-31T16:00:00Z','21',NULL),
                 ('C','finished','game_result','2025-12-31T16:00:00Z','30',NULL),
                 ('D','finished','game_result','2025-12-31T15:59:59Z','21',NULL),
                 ('E','archived','game_result','2026-12-30T06:00:00Z','21',NULL),
                 ('F','finished','resignation','2026-12-30T06:00:00Z','21',NULL),
                 ('G','finished','game_result','2026-12-30T06:00:00Z','21',NULL),
                 ('D29MJ001','finished','game_result','2026-12-30T06:00:00Z','21',NULL);
                INSERT INTO room_participants SELECT room_id,'21','human','human',
                    CASE WHEN room_id='G' THEN 'invited' ELSE 'joined' END FROM rooms;
                INSERT INTO room_participants VALUES('A','30','ai','bound_machine','joined'),
                    ('B','40','ai','bound_machine','joined'),('G','30','ai','system_npc','joined');
                INSERT INTO achievement_matches VALUES
                    ('A',1,'game_result','2026-12-30T06:00:00Z'),('H',1,'game_result','2026-12-30T06:00:00Z');
                ALTER TABLE rooms ADD COLUMN game_type TEXT DEFAULT 'gomoku';
                ALTER TABLE achievement_matches ADD COLUMN game_type TEXT DEFAULT 'chess';
                INSERT INTO achievement_match_participants VALUES
                    ('A','21','human','21','human','win'),('H','21','human','21','human','win');
            """)
        self.collect(END-7*86400, END-60)

    def build_preview(self, refresh=False, **kwargs):
        return preview_job.generate(self.accounts, self.sessions, self.stats, self.key,
                                    duel=self.duel, tarot=self.tarot, refresh=refresh, **kwargs)

    def prepare_preview(self):
        self.cutoff = END-86400-60
        annual.datetime.now.return_value = datetime.fromtimestamp(self.cutoff+30, stats.BJ)
        annual_preview.ROOT.mkdir(mode=0o700)
        self.allow_file = annual_preview.ROOT/"allow.json"
        self.snapshot = annual_preview.ROOT/annual_preview.FILE
        self.allow = dict(year=2026, human_id=21, ai_id=30, binding_id=1, bound_at="2026-10-01 12:00:00")
        self.allow_file.write_text(json.dumps(self.allow))
        with sqlite3.connect(self.accounts) as db:
            db.execute("ALTER TABLE user_bindings ADD COLUMN created_at TEXT")
            db.execute("UPDATE user_bindings SET created_at=?", (self.allow["bound_at"],))
            db.execute("ALTER TABLE toy_users ADD COLUMN is_admin DEFAULT 0")
            db.execute("UPDATE toy_users SET is_admin=1 WHERE id=16")
            db.execute("UPDATE toy_users SET username='月亮🌙' WHERE id=40")
        with sqlite3.connect(self.sessions) as db:
            db.execute("INSERT INTO game_activity_events VALUES(?,'eco','30','ai','play')", (self.cutoff-1,))
            db.execute("INSERT INTO game_activity_events VALUES(?,'leek','30','ai','play')", (self.cutoff,))
            db.execute("INSERT INTO test_results VALUES('21:3','love',?)", (self.cutoff,))
        self.stats = self.root/"preview-stats.db"
        with sqlite3.connect(self.stats) as db:
            stats.initialize(db, self.key.read_bytes())
        self.collect(START, self.cutoff)
        sources = [self.accounts, self.sessions, self.stats, self.duel, self.key]
        before = [p.read_bytes() for p in sources]
        self.build_preview()
        self.assertEqual(before, [p.read_bytes() for p in sources])

    def add_preview_machines(self):
        with sqlite3.connect(self.accounts) as db:
            for uid, name in ((50,"第四台小机"),(51,LONG_NAME+"五"),(52,"未获授权")):
                db.execute("""INSERT INTO toy_users(id,username,is_ai,created_at)
                              VALUES(?,?,1,'2026-10-03 00:00:00')""",(uid,name))
                self.tokens[uid] = server._create_account_jwt(dict(id=uid,username=name,is_ai=True))
            db.executemany("INSERT INTO user_bindings VALUES(?,21,?,'2026-10-04 00:00:00')",[(4,50),(5,51)])

    def test_legacy_preview_expansion_locked_pairs_and_revocation(self):
        self.main_games()
        self.prepare_preview()
        self.add_preview_machines()
        # Exact pre-expansion snapshot shape, including the original pair and ciphertext context.
        with sqlite3.connect(self.snapshot) as db:
            old = json.loads(db.execute("SELECT payload FROM snapshot").fetchone()[0])
            link, = old.pop("bindings")
            old.update(pair=link["pair"], ai=link["ai"])
            db.execute("UPDATE snapshot SET payload=?,checksum=?",preview_job._encode(old))
        args = dict(year=2026,pair=old["pair"])
        self.web(21,"choose",favorite="market",**args)
        self.web(21,"save",revision=0,text="原草稿",**args)
        self.mcp(30,"submit",revision=0,text="原来信",confirm=True,**args)
        with sqlite3.connect(self.snapshot) as db:
            before = db.execute("SELECT * FROM annual_entries ORDER BY kind,role").fetchall()
        self.assertEqual(len(self.web(21,"report")["partners"]),1)
        self.mcp(50,"report",error=True)
        with self.assertRaises(ValueError):
            self.build_preview(expand_bindings=True)
        argv = ["annual_preview","--refresh","--expand-bindings","--accounts",str(self.accounts),
                "--sessions",str(self.sessions),"--statistics",str(self.stats),"--key-file",str(self.key),
                "--duel",str(self.duel),"--tarot",str(self.tarot)]
        with patch("sys.argv",argv), patch("sys.stdout",new_callable=io.StringIO) as log, patch.object(os,"umask"):
            preview_job.main()
            self.assertIn("5 台",log.getvalue())
        with sqlite3.connect(self.snapshot) as db:
            self.assertEqual(before,db.execute("SELECT * FROM annual_entries ORDER BY kind,role").fetchall())
        h = self.web(21,"report")
        handles = [row["pair"] for row in h["partners"]]
        self.assertEqual((len(set(handles)),handles[0]),(5,args["pair"]))
        self.assertEqual(h["games"],old["human"]["games"])
        self.web(16,"report",425)
        self.web(30,"report",403)
        self.mcp(21,"report",error=True)
        for i, uid in enumerate((30,40,9,50,51)):
            ai = self.mcp(uid,"report",path=i%2==0,user_id=21,ai_id=30)
            self.assertEqual(ai["partners"],[dict(pair=handles[i],name=LONG_NAME)])
            for other in set(handles)-{handles[i]}:
                self.assertNotIn(other,str(ai))
                self.mcp(uid,"status",year=2026,pair=other,error=True)
        self.mcp(40,"submit",revision=0,confirm=True,text="冒用",error=True,**args)
        self.mcp(40,"choose",favorite="eco",error=True,**args)
        self.assertEqual(self.web(21,"status",**args)["letter"]["text"],"原草稿")
        self.assertNotIn("原来信",str(self.web(21,"status",**args)))
        self.assertTrue(self.mcp(30,"choose",favorite="market",**args)["choice"]["same"])
        self.assertEqual(self.web(21,"submit",text="回信",confirm=True,revision=1,**args)["letter"]["peer_text"],"原来信")
        other = dict(year=2026,pair=handles[1])
        self.assertNotIn("原来信",str(self.web(21,"status",**other)))
        self.assertFalse(self.mcp(40,"status",**other)["choice"]["submitted"])
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(self.web,21,"submit",text="第二封",confirm=True,revision=0,**other)
            b = pool.submit(self.mcp,40,"submit",text="另一位",confirm=True,revision=0,**other)
            a.result()
            b.result()
        self.assertEqual(self.mcp(40,"status",**other)["letter"]["peer_text"],"第二封")
        self.assertFalse(self.web(21,"status",**other)["choice"]["unlocked"])
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE user_bindings SET created_at='2026-12-29 00:00:00' WHERE id=1")
            db.execute("INSERT INTO user_bindings VALUES(6,21,52,'2026-12-29 00:00:00')")
            db.execute("UPDATE toy_users SET deletion_requested_at_epoch=1,scheduled_delete_at_epoch=2 WHERE id=50")
        self.web(21,"status",403,**args)
        for uid in (30,52):
            self.assertIn("零点开放",self.mcp(uid,"report",error=True))
        self.build_preview(refresh=True)
        self.assertEqual([r["pair"] for r in self.web(21,"report")["partners"]],[handles[i] for i in (1,2,4)])
        self.assertEqual(self.web(21,"status",**other)["letter"]["peer_text"],"另一位")
        self.build_preview(refresh=True,expand_bindings=True)
        fresh = self.mcp(30,"report")["partners"][0]["pair"]
        self.assertNotEqual(fresh,args["pair"])
        self.assertEqual(self.mcp(30,"status",pair=fresh,year=2026)["letter"]["revision"],0)
        self.mcp(30,"status",error=True,**args)
        self.mcp(50,"report",error=True)
        self.assertEqual(self.web(21,"status",**other)["letter"]["peer_text"],"另一位")

    def test_expanded_preview_revocation_during_exchange(self):
        self.main_games()
        self.prepare_preview()
        self.build_preview(refresh=True,expand_bindings=True)
        first, second, third = [r["pair"] for r in self.web(21,"report")["partners"]]
        exchange = annual._exchange

        def unbind(bid):
            def run(*args):
                result = exchange(*args)
                with sqlite3.connect(self.accounts) as db:
                    db.execute("DELETE FROM user_bindings WHERE id=?", (bid,))
                return result
            return run

        # Removing another AI during a write cannot interrupt the selected pair.
        with patch.object(annual,"_exchange",side_effect=unbind(3)):
            self.web(21,"save",year=2026,pair=first,text="保留",revision=0)
        with patch.object(annual,"_exchange",side_effect=unbind(2)):
            self.web(21,"save",403,year=2026,pair=second,text="撤销",revision=0)
        with sqlite3.connect(self.snapshot) as db:
            self.assertEqual(db.execute("SELECT pair FROM annual_entries").fetchall(),[(first,)])
        self.assertEqual(self.web(21,"status",year=2026,pair=first)["letter"]["text"],"保留")
        self.web(21,"status",403,year=2026,pair=third)

    def test_preview_pair_and_checkpoint(self):
        self.main_games()
        self.prepare_preview()
        self.assertEqual(self.snapshot.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            self.build_preview()
        raw = self.snapshot.read_bytes()
        for secret in [*self.tokens.values(), "先到的小机", "空空", "toy_users", "activity_buckets"]:
            self.assertNotIn(secret.encode(), raw)
        self.assertNotIn(self.key.read_bytes(), raw)
        with patch.object(job, "_activity", side_effect=AssertionError), patch.object(job, "load_key", side_effect=AssertionError):
            self.assertEqual(self.web(21, "years")["years"], [2026])
            h = self.web(21, "report", user_id=30, ai_id=40)
            a = self.mcp(30, "report", path=True, user_id=21)
            self.assertEqual(a, self.mcp(30, "report"))
        self.assertEqual(h["preview"]["as_of"], "2026-12-30 23:59:00")
        self.assertIn("互动不带入正式版", a["preview"]["notice"])
        self.assertEqual(h["coverage"][-1][1], h["preview"]["as_of"])
        self.assertEqual([h["profile"][k] for k in ("rank","category_rank","days_here","tests")], [3,2,95,1])
        self.assertEqual([a["profile"][k] for k in ("rank","category_rank","days_here")], [4,2,95])
        self.assertEqual(set(a["preview"]),{"as_of","notice"})
        self.assertEqual([(g["name"],g["days"]) for g in a["games"]], [("瓶中生态",1)])
        self.assertEqual([g["id"] for g in h["games"][:3]], ["garden_cat","duel","eco"])
        self.assertEqual(h["months"][0],dict(month=1,active_days=1,top="双弈",days=1))
        self.assertEqual(h["peak_month"],12)
        self.assertEqual(h["months"][-1],dict(month=12,active_days=4,top="花园与猫咪",days=4))
        self.assertEqual(a["months"],[dict(month=12,active_days=1,top="瓶中生态",days=1)])
        self.assertIn("清晨 5 点多",h["moment"])
        self.assertNotIn("moment",a)
        self.assertEqual(h["highlights"]["duel"]["finished"],2)
        self.assertTrue(h["highlights"]["duel"]["tied"])
        self.assertEqual(len(h["partners"]), 1)
        args = dict(year=2026, pair=h["partners"][0]["pair"])
        self.assertEqual(args["pair"], a["partners"][0]["pair"])
        self.web(30, "report", 403)
        self.mcp(21, "report", error=True)
        self.web(21, "report", 404, year=2025)
        self.mcp(30, "status", error=True, year=2026, pair="forged")
        for action in ("years","report","options","status","choose","save","submit"):
            denied = self.web(16, action, 425, preview=True, user_id=21, **args)
            self.assertIn("零点开放", denied["error"])
            for uid in (40,9):
                self.assertIn("零点开放", self.mcp(uid, action, error=True, preview=True, ai_id=30, **args))

    def test_preview_encrypted_exchange_and_formal_cutover(self):
        self.main_games()
        self.prepare_preview()
        args = dict(year=2026, pair=self.mcp(30,"report")["partners"][0]["pair"])
        self.web(21,"save",text="预览草稿",revision=0,**args)
        self.assertNotIn("预览草稿", str(self.mcp(30,"status",**args)))
        self.mcp(30,"choose",favorite="eco",**args)
        self.assertNotIn("peer_favorite", self.web(21,"status",**args)["choice"])
        self.web(21,"submit",text="预览人类",revision=1,confirm=True,**args)
        self.assertNotIn("预览人类", str(self.mcp(30,"status",**args)))
        self.assertTrue(self.web(21,"choose",favorite="eco",**args)["choice"]["same"])
        self.assertNotIn("peer_text", self.mcp(30,"status",**args)["letter"])
        answer = self.mcp(30,"submit",text="预览小机",revision=0,confirm=True,**args)
        self.assertEqual(answer["letter"]["peer_text"], "预览人类")
        with patch.object(server,"_annual_games",side_effect=AssertionError), patch.object(
                annual,"_exchange",side_effect=AssertionError):
            report = self.mcp(30,"report")
        for secret in ("预览人类","预览小机","choice","letter","options","favorite"):
            self.assertNotIn(secret,str(report))
        self.assertEqual(self.web(21,"status",**args)["letter"]["peer_text"], "预览小机")
        self.web(21,"submit",409,text="改寄",revision=2,confirm=True,**args)
        with sqlite3.connect(self.snapshot) as db:
            entries = list(db.execute("SELECT content FROM annual_entries"))
            self.assertEqual(len(entries),4)
            self.assertTrue(all(s.startswith("dtenc:v1:") for s, in entries))
        with sqlite3.connect(self.accounts) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'annual_%'").fetchone()[0],0)
        raw = self.snapshot.read_bytes()
        for text in ("预览小机","预览人类","预览草稿"):
            self.assertNotIn(text.encode(),raw)
        annual.datetime.now.return_value = datetime.fromtimestamp(END, stats.BJ)
        with patch.object(annual_preview, "config", side_effect=AssertionError):
            self.assertEqual(self.web(21,"years"), dict(years=[],pending=2026))
            self.mcp(30,"status",error=True,**args)
            self.collect(self.cutoff,END)
            self.assertEqual(self.generate(), "归档完成")
            report = self.web(21,"report")
            self.assertNotIn("preview",report)
            self.assertEqual(report["profile"]["days_here"],96)
            self.assertEqual(report["profile"]["tests"],2)
            self.web(21,"status",403,**args)
            fresh = dict(year=2026,pair=report["partners"][0]["pair"])
            state = self.mcp(30,"status",**fresh)
            self.assertEqual(state["letter"]["revision"],0)
            self.assertFalse(state["choice"]["submitted"])
            self.mcp(30,"choose",favorite="leek",**fresh)
            self.web(21,"submit",text="正式寄出",revision=0,confirm=True,**fresh)
            self.assertNotIn("正式寄出",str(self.mcp(30,"status",**fresh)))
        self.assertEqual(self.snapshot.read_bytes(),raw)
        with self.assertRaises(ValueError):
            self.build_preview()
        preview_job.clean(discard_interactions=True)
        self.assertFalse(self.snapshot.exists())
        self.assertTrue(self.allow_file.exists())
        self.assertEqual(self.web(21,"status",**fresh)["letter"]["text"], "正式寄出")

    def test_preview_cli_empty_activity_and_mid_request_revocation(self):
        self.main_games()
        self.prepare_preview()
        preview_job.clean()
        with sqlite3.connect(self.stats) as db:
            db.execute("DELETE FROM activity_buckets")
        with sqlite3.connect(self.sessions) as db:
            db.execute("DELETE FROM test_results")
        self.duel.unlink()
        annual.datetime.now.return_value = datetime.fromtimestamp(self.cutoff-1, stats.BJ)
        with self.assertRaises(ValueError):
            self.build_preview()
        self.assertFalse(self.snapshot.exists())
        annual.datetime.now.return_value = datetime.fromtimestamp(self.cutoff+30, stats.BJ)
        argv = ["annual_preview", "--accounts",str(self.accounts), "--sessions",str(self.sessions),
                "--statistics",str(self.stats), "--key-file",str(self.key),
                "--duel",str(self.duel), "--tarot",str(self.tarot)]
        with patch("sys.argv",argv), patch("sys.stdout",new_callable=io.StringIO) as log, patch.object(os,"umask"):
            preview_job.main()
            self.assertIn("2026-12-30 23:59:00",log.getvalue())
        h = self.web(21,"report")
        self.assertEqual(h["games"],[])
        empty = self.mcp(30,"report",path=True)
        self.assertEqual((empty["games"],empty["game_count"],empty["active_days"]),([],0,0))
        self.assertIsNone(h["title"])
        args = dict(year=2026, pair=h["partners"][0]["pair"])
        self.assertTrue(self.mcp(30,"status",**args)["choice"]["available"])
        with patch("sys.argv",argv+["--refresh"]), patch("sys.stdout",new_callable=io.StringIO), patch.object(os,"umask"):
            preview_job.main()
        self.assertEqual(self.web(21, "report"),h)
        self.web(21,"choose",400,favorite="missing",**args)
        self.mcp(30,"submit",text="仍可寄信",revision=0,confirm=True,**args)
        exchange = annual._exchange

        def revoke(*a):
            result = exchange(*a)
            with sqlite3.connect(self.accounts) as db:
                db.execute("DELETE FROM user_bindings WHERE id=1")
            return result

        with patch.object(annual, "_exchange", side_effect=revoke):
            response = self.web(21,"submit",425,text="不应写入",revision=0,confirm=True,**args)
            self.assertNotIn("仍可寄信",str(response))
        with sqlite3.connect(self.snapshot) as db:
            self.assertEqual(db.execute("SELECT role FROM annual_entries").fetchall(), [("ai",)])

    def test_preview_fail_closed_and_revocation(self):
        self.main_games()
        self.prepare_preview()
        args = dict(year=2026,pair=self.web(21,"report")["partners"][0]["pair"])
        def closed():
            self.web(21,"status",425,**args)
            self.assertIn("零点开放",self.mcp(30,"report",error=True))
        self.allow_file.unlink()
        closed()
        for value in ("{", "[]", '{"year":2026,'+json.dumps(self.allow)[1:],
                      *[json.dumps(dict(self.allow, **change)) for change in (
                          dict(year=2027), dict(binding_id=True), dict(ai_id="30"), dict(other=1),
                          dict(ai_id=40,binding_id=2),dict(bound_at="changed"))]):
            self.allow_file.write_text(value)
            closed()
        self.allow_file.write_text(json.dumps(self.allow))
        self.snapshot.chmod(0o644)
        closed()
        self.snapshot.chmod(0o600)
        raw = self.snapshot.read_bytes()
        self.snapshot.write_bytes(b"broken")
        closed()
        self.snapshot.write_bytes(raw)
        with sqlite3.connect(self.snapshot) as db:
            db.execute("UPDATE snapshot SET payload=x'7B7D'")
        closed()
        self.snapshot.write_bytes(raw)
        for column, value in (("is_ai",0), ("deletion_requested_at_epoch",42), ("deleted_at","2026-12-30")):
            with sqlite3.connect(self.accounts) as db:
                db.execute(f"UPDATE toy_users SET {column}=? WHERE id=30",(value,))
            self.web(21,"report",425)
            with sqlite3.connect(self.accounts) as db:
                db.execute(f"UPDATE toy_users SET {column}=? WHERE id=30",(1 if column=="is_ai" else None,))
        self.web(21,"status",**args)
        with sqlite3.connect(self.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE id=1")
        closed()
        with sqlite3.connect(self.accounts) as db:
            db.execute("INSERT INTO user_bindings VALUES(1,21,30,'2026-12-30 12:00:00')")
        closed()
        self.allow_file.write_text(json.dumps(dict(self.allow,bound_at="2026-12-30 12:00:00")))
        closed()
        preview_job.clean()
        closed()
        self.build_preview()
        self.web(21,"status",403,**args)
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE user_bindings SET id=7 WHERE id=1")
        closed()
        preview_job.clean()
        with self.assertRaises(ValueError):
            self.build_preview()
        self.assertFalse(self.snapshot.exists())

    def sixteen_games(self):
        self.main_games()
        self.soup_players()
        games = ("arcade","camping_plaza","bar","fishing","burger","travel","garden_cat","duel",
                 "eco","leek","turtle_soup","candle","market","forest","workkk","mbti")
        events = []
        for game, count in zip(games, (9,9,9,7,6,3)+(1,)*10):
            month = 11 if game=="travel" else 10
            events.extend((from_bj(f"2026-{month}-{day:02} 05:01:00"),game) for day in range(1,count+1))
        events.append((from_bj("2026-09-30"),"dt_couple50"))
        with sqlite3.connect(self.sessions) as db:
            for uid, kind in (("30","ai"),("21","human")):
                db.executemany("INSERT INTO game_activity_events VALUES(?,?,?,?,'play')",
                               [(stamp,g,uid,kind) for stamp,g in events])
            db.execute("INSERT INTO test_results VALUES('30','love',?)",(from_bj("2026-10-01"),))
        self.save_file("fishing/30/fishing_save.json",{"stats":{"total_casts":450}},START)
        self.save_file("burger/30/save.json",{"reputation":83},START)
        self.save_file("travel/30/state.json",{"visited":["a","b"]},START)
        self.prepare_preview()

    def test_mcp_top_five_preview_and_formal(self):
        with patch.object(annual_records,"_file",wraps=annual_records._file) as read:
            self.sixteen_games()
            for preview in (True, False):
                if not preview:
                    self.collect(self.cutoff,END)
                    self.generate()
                    annual.datetime.now.return_value = datetime.fromtimestamp(END,stats.BJ)
                a = self.mcp(30,"report",year=2026)
                self.assertEqual(a,self.mcp(30,"report",path=True))
                self.assertEqual("preview" in a,preview)
                self.assertEqual(set(a["profile"]),{"name","joined","days_here","rank","category_rank"})
                self.assertEqual(a["game_count"],16)
                self.assertEqual([(g["name"],g["days"]) for g in a["games"]],
                                 [("街机厅",9),("空杯俱乐部",9),("露营广场",9),("AI钓鱼",7),("午间汉堡铺",6)])
                self.assertTrue(all(set(g)=={"name","days","record"} for g in a["games"]))
                self.assertEqual([g["record"] for g in a["games"][3:]],
                                 ["存档快照 · 槽1 · 抛竿 450 次","存档快照 · 槽1 · 口碑 83"])
                self.assertEqual(a["months"][2],dict(month=11,active_days=3,top="旅行",days=3))
                self.assertEqual((a["peak_month"],a["title"]),(10,job.TITLES["arcade"]))
                self.assertEqual((a["active_streak"],a["streak_from"],a["streak_to"]),(10,"2026-09-30","2026-10-09"))
                self.assertIn("清晨 5 点多",a["moment"])
                self.assertEqual(a["highlights"]["soup"]["asks"],5)
                self.assertEqual(a["highlights"]["mind"]["talk_days"],1)
                self.assertEqual(a["highlights"]["mind"]["completed"],1 if preview else 2)
                h = self.web(21,"report")
                self.assertEqual(len(h["games"]),16)
                self.assertTrue(all(("record" in g)==(i<3) for i,g in enumerate(h["games"])))
                self.assertIn("avatar",h["profile"])
                self.assertIn("last",h["games"][0])
                self.assertNotIn(("travel",30),[c.args[:2] for c in read.call_args_list])
        with sqlite3.connect(self.accounts) as db:
            raw, = db.execute("SELECT report FROM annual_reports WHERE year=2026 AND user_id=30").fetchone()
        games = json.loads(raw)["games"]
        self.assertEqual(len(games),16)
        self.assertTrue(all(("record" in g)==(i<5) for i,g in enumerate(games)))

    def test_mcp_old_snapshot_uses_only_frozen_evidence(self):
        self.sixteen_games()
        with sqlite3.connect(self.snapshot) as db:
            data = json.loads(db.execute("SELECT payload FROM snapshot").fetchone()[0])
            games = data["bindings"][0]["ai"]["games"]
            for game in games[3:5]:
                game.pop("record")
            games[4].pop("last")
            db.execute("UPDATE snapshot SET payload=?,checksum=?",preview_job._encode(data))
        with patch.object(annual_records,"_file",side_effect=AssertionError):
            top = self.mcp(30,"report")["games"]
        self.assertEqual(top[3]["record"],"10 月 7 日打卡")
        self.assertNotIn("record",top[4])

    def test_top_three_personal_evidence(self):
        self.main_games()
        with patch.object(annual_records, "_file", wraps=annual_records._file) as read:
            self.publish()
        self.assertNotIn(("burger",21), [c.args[:2] for c in read.call_args_list])
        human = self.web(21,"report")
        games = human["games"]
        self.assertEqual([(g["name"],g["days"]) for g in games[:3]],
                         [("花园与猫咪",5),("双弈",4),("瓶中生态",4)])
        self.assertEqual([g.get("record") for g in games[:3]],
                         ["12 月 31 日打卡","12 月玩了 3 天","12 月玩了 4 天"])
        self.assertTrue(all("record" not in g for g in games[3:]))
        self.assertEqual([g["days"] for g in games if g["name"]=="海龟汤"],[1])
        self.assertNotIn("internal_unused_game",str(human))
        ai = self.mcp(30,"report",path=True)
        details = {g["name"]:g.get("record") for g in ai["games"]}
        self.assertEqual(details["瓶中生态"], "存档快照 · 槽2 · 存活 2 种生物")
        self.assertEqual(details["花园与猫咪"], "存档快照 · 槽1 · 图鉴 3 种")
        with sqlite3.connect(self.duel) as db:
            self.assertEqual(annual_records._duel(db, {30:1,40:1}, from_bj("2026-01-01"), END, lambda *_:None)[30]["wins"], 1)

    def test_monthly_activity_and_private_hour(self):
        self.main_games()
        # The October champion has 10 distinct days in 13 site days. Three
        # consecutive months lead with Duel, then all tests together win December.
        played = [("09-30", "duel"), ("11-04", "duel"), ("12-01", "mbti"), ("12-01", "love"),
                  ("12-02", "dnd"), ("12-02", "duel"), ("12-02", "duel")]
        played += [(f"10-{d:02}", "duel" if d<=10 else "eco") for d in range(1,14)]
        with sqlite3.connect(self.sessions) as db:
            db.executemany("INSERT INTO game_activity_events VALUES(?,?,'16','human','play')",
                           [(from_bj("2026-"+day+" 12:00:00"),g) for day,g in played])
            db.executemany("INSERT INTO game_activity_events VALUES(?,?,'16','human','play')", [
                (from_bj("2026-09-30 03:00:00"), "dt_couple50"),
                (from_bj("2026-10-01 00:00:00"), "unknown"),
                (from_bj("2026-10-01 06:00:00"), "eco"),
                (from_bj("2026-11-04 05:01:00"), "eco"),
                (from_bj("2026-11-04 05:59:59"), "duel")])
            db.execute("INSERT INTO test_results VALUES('16','mbti',?)", (from_bj("2026-12-01"),))
            db.execute("INSERT INTO test_results VALUES('16:2','dnd',?)", (from_bj("2026-12-03"),))
            db.execute("INSERT INTO game_activity_events VALUES(?,'eco','16','ai','play')", (START,))
        self.collect(START, END-7*86400)
        self.publish()
        r = self.web(16,"report",user_id=21)
        self.assertEqual(r["months"], [
            dict(month=9,active_days=1,top="双弈",days=1),
            dict(month=10,active_days=13,top="双弈",days=10),
            dict(month=11,active_days=1,top="双弈",days=1),
            dict(month=12,active_days=3,top="测试",days=3)])
        self.assertEqual((r["active_days"],r["peak_month"]), (18,10))
        self.assertEqual((r["streak_from"],r["streak_to"],r["active_streak"]), ("2026-09-30","2026-10-13",14))
        self.assertEqual(r["games"][0]["record"],"9 至 11 月，连续 3 个月最常玩")
        self.assertEqual(r["moment"],"11 月 4 日清晨 5 点多，你在玩双弈。")
        self.assertNotIn("05:59",str(r))
        other = self.mcp(30,"report",user_id=16)
        self.assertNotIn("moment",other)
        self.assertEqual(other["months"],[dict(month=12,active_days=1,top="双弈",days=1)])
        self.assertNotIn("months",self.mcp(9,"report"))

    def test_22_collected_days_plus_five_tests_and_four_matches(self):
        self.main_games()
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE toy_users SET created_at='2026-09-01 00:00:00' WHERE id=16")
        with sqlite3.connect(self.sessions) as db:
            db.executemany("INSERT INTO game_activity_events VALUES(?,'eco','16','human','play')",
                           [(START+i*86400,) for i in range(22)])
            db.executemany("INSERT INTO test_results VALUES(?,?,?)", [
                ("16",game,from_bj(f"2026-09-{day}"))
                for day,game in enumerate(("love","mbti","dnd","ecr","humanity"),18)] + [
                ("16:5","love",from_bj("2026-09-18 23:59:59")),
                ("16:6","love",from_bj("2026-09-17")), ("guest:16","love",from_bj("2026-09-16")),
                ("16","aidep",from_bj("2026-01-01")-1), ("16","enneagram",END)])
        with sqlite3.connect(self.duel) as db:
            db.executemany("""INSERT INTO rooms VALUES(?,'finished','game_result',?,'16',NULL,'gomoku')""",
                           [(f"R{day}",f"2026-09-{day}T15:59:59Z") for day in range(23,27)])
            db.execute("""INSERT INTO room_participants SELECT room_id,'16','human','human','joined'
                          FROM rooms WHERE room_id LIKE 'R%'""")
            db.execute("INSERT INTO room_participants VALUES('C','16','ai','bound_machine','joined')")
        self.collect(START,END-7*86400)
        self.publish()
        r = self.web(16,"report")
        self.assertEqual((r["active_days"],r["active_streak"],r["streak_from"],r["streak_to"]),
                         (31,31,"2026-09-18","2026-10-18"))
        self.assertEqual([(g["id"],g["days"]) for g in r["games"]],[("eco",22),("tests",5),("duel",4)])
        self.assertEqual(r["months"],[dict(month=9,active_days=13,top="测试",days=5),
                                      dict(month=10,active_days=18,top="瓶中生态",days=18)])
        self.assertEqual(r["highlights"]["mind"]["completed"],5)
        self.assertEqual(r["highlights"]["duel"]["finished"],4)
        self.assertEqual(r["coverage"][0][0],"2026-09-27 05:01:43")

    def test_month_gap_and_annual_evidence(self):
        # Regenerate trusted buckets with all of October missing. Completion
        # days on both sides of midnight count without extending either coverage segment.
        self.stats = self.root/"disjoint.db"
        with sqlite3.connect(self.stats) as db:
            stats.initialize(db,self.key.read_bytes())
        with sqlite3.connect(self.sessions) as db:
            db.executemany("INSERT INTO test_results VALUES('16',?,?)", [
                ("love",START-1), ("dnd",from_bj("2026-09-30 23:59:59")),
                ("mbti",from_bj("2026-10-01")), ("ecr",from_bj("2026-11-01")),
                ("humanity",END)])
            db.executemany("INSERT INTO game_activity_events VALUES(?,?,'16','human','play')", [
                (from_bj("2026-10-01"),"duel"),(from_bj("2026-11-01 07:00:00"),"eco"),
                (from_bj("2026-11-02 07:00:00"),"travel"),(END,"duel")])
        self.collect(START,from_bj("2026-10-01"))
        self.collect(from_bj("2026-11-01"),END+60)
        self.generate()
        r = self.web(16,"report")
        self.assertEqual(r["coverage"], [["2026-09-27 05:01:43","2026-10-01 00:00:00"],
                                         ["2026-11-01 00:00:00","2027-01-01 00:00:00"]])
        self.assertEqual(r["months"],[dict(month=9,active_days=2,top="测试",days=2),
                                      dict(month=10,active_days=1,top="测试",days=1),
                                      dict(month=11,active_days=2,top="旅行",days=1)])
        self.assertEqual((r["active_days"], r["peak_month"]), (5,9))
        self.assertEqual((r["games"][0]["days"], r["title"]), (4,job.TITLES["tests"]))
        self.assertNotIn("duel",[g["id"] for g in r["games"]])
        self.assertEqual(r["highlights"]["mind"]["completion_days"],4)
        self.assertNotIn("moment",r)
        self.assertEqual((r["active_streak"],r["streak_from"],r["streak_to"]),
                         (2,"2026-09-30","2026-10-01"))

    def test_months_include_chat_only_and_leap_day(self):
        start = from_bj("2028-01-01")
        days = (1 << 59) | (1 << 60)
        report = job._report({stats.SITE:days, "deeptalk":days}, [], {}, start)
        self.assertEqual(report["months"],[dict(month=2,active_days=1),dict(month=3,active_days=1)])
        self.assertEqual((report["peak_month"],report["streak_from"],report["streak_to"]),
                         (2,"2028-02-29","2028-03-01"))
        self.assertNotIn("moment",report)

    def test_catalog_for_two_empty_partners(self):
        with sqlite3.connect(self.accounts) as db:
            db.execute("INSERT INTO user_bindings VALUES(3,16,9)")
        self.publish()
        h = self.web(16,"report")
        a = self.mcp(9,"report")
        self.assertEqual((h["games"],a["games"],h["highlights"]), ([],[],{}))
        self.assertEqual((a["game_count"],a["active_days"]),(0,0))
        args = dict(year=2026,pair=a["partners"][0]["pair"])
        options = self.web(16,"options")
        self.assertEqual(options,self.mcp(9,"options",path=True))
        ids = {g["id"] for g in options["options"]}
        self.assertTrue({"turtle_soup","eco","garden_cat","duel","fishing"} <= ids)
        with patch.dict(server.GAME_MAINTENANCE, {"eco":{"enabled":True}}), patch.object(
                server.autochess_adapter,"enabled",return_value=False):
            for bad in ("annual","account","admin","bdsmtest","attribute","fake","tests","eco","autochess",None,[]):
                self.assertNotIn(bad,[g["id"] for g in self.web(16,"options")["options"]])
                self.web(16,"choose",400,**args,favorite=bad)
                self.mcp(9,"choose",error=True,**args,favorite=bad)
        self.web(16,"choose",**args,favorite="eco")
        self.assertNotIn("瓶中生态",str(self.mcp(9,"status",**args)))
        self.mcp(9,"submit",revision=0,text="先寄信",confirm=True,**args)
        self.assertNotIn("先寄信",str(self.web(16,"status",**args)))
        self.assertFalse(self.mcp(9,"choose",**args,favorite="duel")["choice"]["same"])
        self.assertFalse(self.web(16,"status",**args)["letter"]["unlocked"])
        self.web(16,"submit",revision=0,text="收到",confirm=True,**args)
        self.assertEqual(self.mcp(9,"status",**args)["letter"]["peer_text"],"收到")
        self.assertEqual(self.web(16,"report"),h)
        self.assertEqual(self.mcp(9,"report"),a)

    def soup_players(self):
        with sqlite3.connect(self.accounts) as db:
            db.executescript("""
                CREATE TABLE players(id INTEGER PRIMARY KEY,user_id INTEGER,is_ai INTEGER,is_guest INTEGER,
                    ask_count INTEGER,game_count INTEGER,win_count INTEGER,created_at TEXT);
                INSERT INTO players VALUES(1,16,0,0,133,7,1,'2026-12-27 00:00:00'),
                    (2,16,1,0,777,77,7,'2026-12-28 00:00:00'),(3,16,0,1,888,88,8,'2026-12-28 00:00:00'),
                    (4,30,1,0,5,1,0,'2026-12-28 00:00:00'),(5,21,0,0,133,7,1,'2026-12-28 00:00:00'),
                    (6,16,0,0,666,66,6,'2027-01-01 00:00:00');
            """)

    def test_frozen_soup_no_dates_no_ranking_or_rollover(self):
        self.soup_players()
        self.generate()
        self.assertNotIn("_frozen", self.web(16,"report")["profile"])
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE players SET ask_count=999")
        self.publish()
        h = self.web(16,"report")
        self.assertEqual((h["games"],h["game_count"],h["title"],h["active_days"]),([],1,None,0))
        self.assertNotIn("months", h)
        self.assertNotIn("moment", h)
        self.assertEqual(h["highlights"],{"soup":dict(solved_games=7,asks=133,wins=1,cumulative=True)})
        self.assertEqual(self.mcp(30,"report")["highlights"]["soup"]["asks"],5)
        end=from_bj("2028-01-01")
        self.collect(end-60,end)
        self.generate(2027,end)
        annual.datetime.now.return_value=datetime.fromtimestamp(end,stats.BJ)
        self.assertEqual(self.web(16,"report")["game_count"],0)
        self.assertEqual(self.web(16,"report",year=2026),h)

    def test_completion_union_and_individual_submissions(self):
        with sqlite3.connect(self.sessions) as db:
            db.execute("DROP TABLE deeptalk_rounds")
            db.executescript("""
                CREATE TABLE deeptalk_rounds(human_id,ai_id,sharing_mode,human_submitted,ai_submitted);
                INSERT INTO deeptalk_rounds VALUES
                  (16,30,'single_ai','2026-01-01T00:00:00+08:00','2026-12-31T15:59:59.999999+00:00'),
                  (16,30,'bound_shared','2026-12-29T16:00:00Z','2026-12-28T10:00:00Z'),
                  (16,30,'single_ai','2026-12-31T16:00:00Z','2025-12-31T15:59:59Z');
            """)
            games=sorted(job.TESTS)[:14]
            db.executemany("INSERT INTO test_results VALUES('16',?,?)",[(game,START+i) for i,game in enumerate(games)])
            db.execute("INSERT INTO test_results VALUES('16:3',?,?)",(games[0],START+86400))
            db.execute("INSERT INTO game_activity_events VALUES(?,'mbti','16','human','play')",(END-20,))
            db.execute("INSERT INTO game_activity_events VALUES(?,'love','16','human','play')",(END-10,))
        self.publish()
        report=self.web(16,"report")
        self.assertEqual(report["games"],[dict(id="tests",name="测试",days=3,last="2026-12-31",record="2 个月都有足迹")])
        self.assertEqual(report["highlights"]["mind"],dict(completed=14,completion_days=2,peak=14,submissions=2,talk_days=2))
        self.assertEqual(self.mcp(30,"report")["highlights"]["mind"]["submissions"],1)
        self.assertNotIn("_frozen",str(report))

    def test_off_board_duel_and_soup_no_double_count(self):
        self.main_games()
        self.soup_players()
        with sqlite3.connect(self.accounts) as db:
            db.executescript("""
                CREATE TABLE game_logs(player_id,type,created_at);
                INSERT INTO game_logs VALUES(5,'ask','2026-12-31 13:00:00');
            """)
        with sqlite3.connect(self.sessions) as db:
            db.execute("INSERT INTO game_activity_events VALUES(?,'eco','21','human','play')",(END-30*86400,))
            db.executemany("INSERT INTO test_results VALUES('21',?,?)",
                           [(g,END-i*86400+10) for i,g in enumerate(("dnd","humanity","enneagram","ecr","aidep"),1)])
        self.collect(END-31*86400,END-7*86400)
        self.publish()
        report=self.web(21,"report")
        self.assertEqual([g["id"] for g in report["games"][:3]],["tests","eco","garden_cat"])
        self.assertEqual(report["highlights"]["duel"],dict(finished=3,wins=2,variants=2,top="五子棋",top_count=2))
        self.assertEqual(report["highlights"]["soup"]["asks"],133)
        self.assertEqual(next(g["days"] for g in report["games"] if g["id"]=="turtle_soup"),1)
        ai=self.mcp(30,"report")
        self.assertIn("双弈",[g["name"] for g in ai["games"]])
        self.assertEqual(ai["highlights"]["duel"]["finished"],1)

    def test_refresh_keeps_ciphertexts_pair_and_revisions(self):
        self.main_games()
        self.prepare_preview()
        h=self.web(21,"report")
        args=dict(pair=h["partners"][0]["pair"],year=2026)
        self.assertEqual(self.web(21,"options")["options"],self.mcp(30,"options")["options"])
        self.web(21,"choose",favorite="market",**args)
        self.web(21,"save",revision=0,text="草稿",**args)
        self.mcp(30,"submit",revision=0,text="来信",confirm=True,**args)
        def entries():
            with sqlite3.connect(self.snapshot) as db:
                return list(db.execute("SELECT * FROM annual_entries ORDER BY kind,role"))
        before=entries()
        with self.assertRaises(PermissionError):
            preview_job.clean()
        self.soup_players()
        with patch.object(preview_job, "_verify", side_effect=ValueError("revoked")), self.assertRaises(ValueError):
            self.build_preview(refresh=True)
        self.assertEqual(self.web(21,"report"),h)
        self.assertEqual(before,entries())
        with patch.dict(os.environ,DEEPTALK_SAVE_KEY_FILE="unavailable"):
            self.build_preview(refresh=True)
        self.assertEqual(before,entries())
        self.assertEqual(self.web(21,"report")["highlights"]["soup"]["asks"],133)
        self.assertEqual(self.web(21,"status",**args)["letter"]["text"],"草稿")
        self.assertNotIn("来信",str(self.web(21,"status",**args)))
        self.assertNotIn("草稿",str(self.mcp(30,"status",**args)))
        choice = self.mcp(30,"choose",favorite="market",**args)["choice"]
        self.assertTrue(choice["same"])
        self.assertEqual(choice["badge"]["name"],"默契百分百")
        self.assertEqual(self.web(21,"submit",revision=1,text="回信",confirm=True,**args)["letter"]["peer_text"],"来信")
        self.build_preview(refresh=True)
        self.assertEqual(self.mcp(30,"status",**args)["letter"]["peer_text"],"回信")
        for report in (self.mcp(30,"report"), self.web(21,"report")):
            self.assertEqual(report["partners"][0]["badges"].count(choice["badge"]),1)
            self.assertNotIn("来信",str(report))
        raw=self.snapshot.read_bytes()
        self.allow_file.write_text(json.dumps(dict(self.allow,ai_id=40,binding_id=2)))
        with self.assertRaises(ValueError):
            self.build_preview(refresh=True)
        self.assertEqual(raw,self.snapshot.read_bytes())
        self.web(21,"report",425)
        self.mcp(40,"status",error=True,**args)

    def test_achievement_only_dates_before_and_inside_coverage(self):
        self.main_games()
        # Only the achievement source survives. No bucket and no current room.
        with sqlite3.connect(self.duel) as db:
            db.executescript("""
                DROP TABLE rooms;
                DROP TABLE room_participants;
                UPDATE achievement_match_participants SET player_id='16', subject_id='16';
                UPDATE achievement_matches SET terminal_at='2026-09-26T23:59:59+08:00' WHERE room_id='A';
            """)
        self.publish()
        report = self.web(16, "report")
        self.assertEqual(report["highlights"]["duel"]["finished"], 2)
        self.assertEqual(report["games"], [dict(id="duel", name="双弈", days=2, last="2026-12-30", record="2 个月都有足迹")])
        self.assertEqual(report["active_days"], 2)

    def test_puzzle_and_talk_dates_preview_refresh_and_year_end(self):
        self.main_games()
        with sqlite3.connect(self.sessions) as db:
            db.executescript("""
                CREATE TABLE puzzle_box_progress(ai_user_id INTEGER,puzzle_id TEXT,status TEXT,
                    opened_at TEXT,solved_at TEXT,PRIMARY KEY(ai_user_id,puzzle_id));
                INSERT INTO puzzle_box_progress VALUES
                  (30,'a','solved','2025-12-31 15:59:59','2025-12-31 16:00:00'),
                  (30,'b','solved','2026-01-01 16:00:00','2026-01-01 16:01:00'),
                  (30,'c','opened','2026-01-02 16:00:00',NULL),
                  (30,'d','solved','2026-12-30 15:59:00','2026-12-30 16:00:00'),
                  (30,'e','solved','bad','2026-12-31 16:00:00'),
                  (21,'f','solved','2026-02-01 00:00:00','2026-02-02 00:00:00'),
                  (9,'g','solved','2026-03-01 00:00:00','2026-03-03 00:00:00');
                DROP TABLE deeptalk_rounds;
                CREATE TABLE deeptalk_rounds(human_id,ai_id,sharing_mode,created_at,human_submitted,ai_submitted);
                INSERT INTO deeptalk_rounds VALUES
                  (21,30,'bound_shared','2026-02-02T16:00:00Z','2026-02-04T00:00:00+08:00','2026-02-05T00:00:00Z'),
                  (21,30,'single_ai','2026-02-04T10:00:00Z',NULL,'2026-02-06T00:00:00Z'),
                  (30,21,'single_ai','2026-02-09T00:00:00Z',NULL,'2026-02-09T00:00:00Z');
            """)
        self.prepare_preview()
        h = self.web(21,"report")
        a = self.mcp(30,"report",path=True)
        self.assertEqual(h["months"][1],dict(month=2,active_days=2))
        self.assertEqual((h["talk_days"],h["highlights"]["mind"]["submissions"]),(3,1))
        self.assertEqual(a["months"][:2],[dict(month=1,active_days=3,top="解谜盲盒",days=3),
                                          dict(month=2,active_days=1)])
        self.assertEqual(a["games"][0],dict(name="解谜盲盒",days=3,record="年内解开 2 道谜题"))
        self.assertEqual((a["title"],a["active_days"]),(job.TITLES["puzzle_box"],5))
        self.assertNotIn("coverage",a)
        self.assertIn("北京时间",a["basis"])
        self.assertEqual(a["preview"]["as_of"],h["coverage"][-1][1])
        self.build_preview(refresh=True)
        self.assertEqual(self.mcp(30,"report"),a)
        self.collect(self.cutoff,END)
        self.generate()
        annual.datetime.now.return_value = datetime.fromtimestamp(END,stats.BJ)
        final = self.mcp(30,"report")
        self.assertEqual((final["games"][0]["days"],final["games"][0]["record"]),(5,"年内解开 3 道谜题"))
        self.assertEqual(final["months"][:2],a["months"][:2])
        other = self.mcp(9,"report")
        self.assertEqual((other["active_days"],other["games"][0]["record"]),(2,"年内解开 1 道谜题"))

    def test_soup_backup_days_live_room_and_preview_union(self):
        self.main_games()
        self.soup_players()
        with sqlite3.connect(self.accounts) as db:
            db.executescript("""
                UPDATE toy_users SET created_at='2026-01-01 00:00:00' WHERE id IN (16,21,30);
                UPDATE players SET created_at='2026-01-02 00:00:00';
                CREATE TABLE rooms(id TEXT PRIMARY KEY,created_by,created_at,status,winner_id,finished_at);
                CREATE TABLE game_logs(room_id,player_id,type,content,created_at);
                INSERT INTO rooms VALUES
                    ('normal',5,'2026-02-07 14:00:00','playing',NULL,NULL),
                    ('admin',5,'2026-04-01 00:00:00','finished',5,'2026-04-01 01:00:00'),
                    ('wrong',5,'2026-04-02 00:00:00','playing',NULL,NULL),
                    ('other',4,'2026-04-03 00:00:00','playing',NULL,NULL);
                INSERT INTO game_logs VALUES
                    ('normal',5,'system','游戏开始','2026-02-07 14:00:01'),
                    ('admin',5,'system','其他信息','2026-04-01 00:00:01'),
                    ('wrong',4,'system','游戏开始','2026-04-02 00:00:01'),
                    ('other',5,'system','游戏开始','2026-04-03 00:00:01'),
                    ('admin',5,'ask','游戏开始','2026-02-01 01:00:00');
            """)
        with sqlite3.connect(self.sessions) as db:
            db.execute("DELETE FROM game_activity_events WHERE game IN ('soup','turtle_soup','eco') AND identity_id='21'")
            db.executemany("INSERT INTO game_activity_events VALUES(?,?,'21','human','play')",
                           [(from_bj(f'2026-10-{d:02}'),'eco') for d in range(1,11)])
        self.prepare_preview()
        initial = self.web(21,"report")
        self.assertEqual(next(g["days"] for g in initial["games"] if g["id"]=="turtle_soup"),2)
        files = [self.root/"first.db",self.root/"second.db"]
        for i, path in enumerate(files):
            with sqlite3.connect(self.accounts) as src, sqlite3.connect(path) as db:
                src.backup(db)
                db.executemany("INSERT INTO game_logs VALUES('x',5,'ask','不能保留的提问',?)",
                               [(f"2026-02-{d:02} 23:59:59",) for d in range(1+i*2,5+i*2)])
                db.executemany("INSERT INTO rooms VALUES(?,5,?,'playing',NULL,NULL)",
                               [(str(d),f"2026-02-{d:02} 01:00:00") for d in range(8+i,10+i)])
                db.execute("INSERT INTO game_logs SELECT id,5,'system','游戏开始',created_at FROM rooms WHERE id IN ('8','9','10')")
                db.executescript("""
                    INSERT INTO game_logs VALUES('x',4,'ask','密文之外','2026-05-01 00:00:00'),
                        ('x',5,'ask','','2025-12-31 23:59:59'),('x',5,'ask','','2027-01-01 00:00:00'),
                        ('x',3,'ask','','2026-03-01 00:00:00'),('x',2,'guess','','2026-03-02 00:00:00'),
                        ('x',1,'ask','','2026-03-03 00:00:00'),('x',6,'ask','','2026-03-04 00:00:00'),
                        ('x',99,'ask','','2026-03-05 00:00:00');
                    INSERT INTO players SELECT 99,21,0,0,0,0,0,created_at FROM players WHERE id=5;
                    UPDATE players SET created_at='2026-01-03 00:00:00' WHERE id=6;
                """)
                if i:
                    db.execute("UPDATE toy_users SET created_at='2026-01-01 00:00:01' WHERE id=16")
                else:
                    db.execute("UPDATE players SET user_id=21 WHERE id=1")
                db.commit()
            path.chmod(0o400)
        output = annual_soup.DEFAULT
        before = [p.read_bytes() for p in [*files,self.accounts,self.stats]]
        argv = ["annual_soup","--accounts",str(self.accounts),"--key-file",str(self.key),
                "--snapshot",str(files[0]),"--snapshot",str(files[1]),"--snapshot",str(files[0])]
        with patch("sys.argv",argv), patch("sys.stdout",new_callable=io.StringIO), patch.object(os,"umask"):
            annual_soup.main()
        self.assertEqual(before,[p.read_bytes() for p in [*files,self.accounts,self.stats]])
        self.assertEqual((output.parent.stat().st_mode&0o777,output.stat().st_mode&0o777),(0o700,0o600))
        raw = output.read_bytes()
        data = json.loads(raw)
        self.assertEqual(sorted(n.bit_count() for n in data["days"].values()),[1,10])
        self.assertTrue(all(len(token)==64 for token in data["days"]))
        for value in ("不能保留的提问","密文之外","游戏开始",LONG_NAME,"user_id","created_at"):
            self.assertNotIn(value.encode(),raw)
        with self.assertRaises(FileExistsError):
            annual_soup.extract(self.accounts,files,self.key,output)
        with self.assertRaises(ValueError):
            self.build_preview(refresh=True,soup_days=self.key)
        self.build_preview(refresh=True)
        report = self.web(21,"report")
        self.assertEqual(report["coverage"],initial["coverage"])
        self.assertEqual(report["active_days"],initial["active_days"]+8)
        self.assertEqual(report["months"][1],dict(month=2,active_days=10,top="海龟汤",days=10))
        self.assertEqual([(g["id"],g["days"]) for g in report["games"][:2]],[("eco",10),("turtle_soup",10)])
        self.assertEqual(report["highlights"]["soup"],initial["highlights"]["soup"])
        self.assertEqual(self.mcp(30,"report")["months"][0],dict(month=5,active_days=1,top="海龟汤",days=1))
        self.collect(self.cutoff,END)
        self.assertEqual(job.generate(self.accounts,self.sessions,self.stats,self.key,2026,now=END,
                         duel=self.duel,tarot=self.tarot),"归档完成")
        annual.datetime.now.return_value=datetime.fromtimestamp(END,stats.BJ)
        final = self.web(21,"report")
        self.assertEqual(final["months"][1],report["months"][1])
        self.assertEqual(final["highlights"]["soup"]["asks"],133)
        self.assertFalse(self.web(16,"report")["games"])
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE players SET created_at='2026-01-04 00:00:00' WHERE id=5")
            db.execute("UPDATE toy_users SET deleted_at='2026-12-31 01:00:00' WHERE id=30")
        masks = {}
        annual_soup.merge(output,self.key.read_bytes(),self.accounts,[(21,0),(30,1)],END,masks)
        self.assertEqual(masks,{})
        data["days"].clear()
        output.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            annual_soup.merge(output,self.key.read_bytes(),self.accounts,[(21,0)],END,masks)
        restored = self.web(21,"report")
        self.assertEqual(len(restored.pop("partners")),len(final.pop("partners"))-1)
        self.assertEqual(restored,final)

    def test_business_tables_roles_dates_and_no_content_columns(self):
        with sqlite3.connect(self.accounts) as db:
            db.executescript("""
                CREATE TABLE players(id INTEGER PRIMARY KEY,user_id,is_guest,is_ai);
                CREATE TABLE rooms(id INTEGER PRIMARY KEY,created_by,created_at,winner_id,status,finished_at);
                CREATE TABLE game_logs(player_id,type,created_at,room_id,content);
                INSERT INTO players VALUES(7,21,0,0),(8,30,0,1),(9,30,0,1),(21,21,1,0),(30,30,0,0);
                INSERT INTO rooms(winner_id,status,finished_at) VALUES(7,'finished','2026-01-01 00:00:00'),
                    (7,'finished','2027-01-01 00:00:00'),(8,'waiting','2026-12-23 00:00:00'),
                    (21,'finished','2026-12-31 23:59:59'),(30,'finished','2026-12-20 00:00:00');
                UPDATE rooms SET created_by=7,created_at='2025-12-31 23:50:00';
                INSERT INTO game_logs SELECT 7,'system',created_at,id,'游戏开始' FROM rooms;
                INSERT INTO game_logs(player_id,type,created_at) VALUES(8,'ask','2026-12-31 23:59:59'),(9,'ask','2026-12-29 00:00:00'),
                    (8,'guess','2026-10-01 00:00:00'),(8,'ask','2027-01-01 00:00:00'),
                    (8,'hint_accept','2026-05-02 00:00:00'),(9,'hint_reject','2026-05-02 18:00:00'),
                    (8,'auto_hint','2026-05-03 00:00:00'),(8,'system','2026-05-04 00:00:00'),
                    (7,'guess','2026-01-01 00:00:00'),(30,'ask','2026-03-04 00:00:00');
                CREATE TABLE player_daily_asks(player_id,beijing_date,ask_count);
                INSERT INTO player_daily_asks VALUES(8,'2026-06-02',10);
            """)
        with sqlite3.connect(self.sessions) as db:
            db.executescript("""
                CREATE TABLE puzzle_box_progress(ai_user_id,puzzle_id,status,solved_at);
                INSERT INTO puzzle_box_progress VALUES(30,'a','solved','2025-12-31 16:00:00'),
                  (30,'b','opened',NULL),(30,'c','solved','2026-12-31 16:00:00'),
                  (21,'d','solved','2026-12-31 15:59:59');
                CREATE TABLE ciyuwu_sessions(player_id TEXT PRIMARY KEY,user_id,meta_data,last_active);
                INSERT INTO ciyuwu_sessions VALUES('30',30,'{"runs":8}','2026-12-31 22:00:00');
            """)
        with sqlite3.connect(self.tarot) as db:
            db.executescript("""
                CREATE TABLE tarot_sessions(id,human_user_id,created_at,updated_at);
                CREATE TABLE tarot_receipts(session_id,kind);
                INSERT INTO tarot_receipts VALUES('a','draw'),('a','reveal'),('b','draw');
            """)
            db.executemany("INSERT INTO tarot_sessions VALUES(?,?,?,?)",
                           [('a',21,START,END-1),('b',21,START,END),('c',21,START,END-1)])
        result = annual_records.collect({g:{21:0,30:1} for g in ("ciyuwu","tarot")},
            from_bj("2026-01-01"),END,sessions=self.sessions,tarot=self.tarot)
        with sqlite3.connect(self.accounts) as db:
            self.assertEqual(annual_records._soup(db,{21:0,30:1},from_bj("2026-01-01"),END,lambda *_:None),
                             {21:{"wins":1},30:{"asks":2}})
        self.publish()
        human = self.web(21, "report")
        ai = self.mcp(30, "report")
        self.assertNotIn("puzzle_box", [g["id"] for g in human["games"]])
        self.assertEqual(human["months"][0], dict(month=1,active_days=1,top="海龟汤",days=1))
        games = {g["name"]:g for g in ai["games"]}
        self.assertEqual(games["海龟汤"]["days"],4)
        self.assertEqual(ai["highlights"]["soup"],dict(asks=2))
        self.assertEqual(games["解谜盲盒"]["days"],1)
        self.assertEqual(ai["months"][0],dict(month=1,active_days=1,top="解谜盲盒",days=1))
        self.assertEqual(ai["active_days"],5)
        self.assertEqual(result["ciyuwu"],{30:"存档快照 · 槽1 · 记录 8 局"})
        self.assertEqual(result["tarot"],{21:"年内留存 · 抽牌 1 次"})

    def test_local_only_snapshots_and_bad_saves(self):
        self.save_file("forest/30/forest_save.json",{"souvenirs":["a","b"],"total_lines_started":99})
        self.save_file("workkk/30:5/game_state.json",{"day_count":8})
        self.save_file("workkk/30/game_state.json",{"day_count":88},END)
        self.save_file("delve/30/"+annual_records.delve.LEGACY_SAVE_NAMES[0],{"max_depth_m":59.5})
        self.save_file("nowhere/30/save.json",{"format":"cedartoy.nowhere.v1","upstream":annual_records.nowhere.VERSION,
            "generation":"id","files":{"journey.json":{"save_version":1,"walk_step_counter":310}},"runtime":{}})
        self.save_file("nowhere/40/save.json",{"bad":"never expose this"})
        self.save_file("workkk/40/game_state.json",{"day_count":True})
        (self.root/"saves/workkk/40:2").symlink_to(self.root/"saves/workkk/30:5",target_is_directory=True)
        detroit = annual_records.detroit_adapter
        with patch.dict(os.environ, DETROIT_MAPPING_SECRET="test-only"), patch.object(
                detroit,"_mcp_call_unlocked",side_effect=AssertionError("no remote requests")):
            state = self.root/"saves/detroit/30:12"/detroit.STATE_NAME
            state.parent.mkdir(parents=True)
            state.write_bytes(detroit._fernet().encrypt(json.dumps(dict(version=1,save_id="private",
                summary={"ending_progress":{"discovered":7},"name":"secret"},updated_at=END-1)).encode()))
            os.utime(state,(END-1,END-1))
            results = annual_records.collect({g:{30:1,40:1} for g in ("forest","workkk","delve","nowhere","detroit")},
                START,END,sessions=None,tarot=None)
        for game, expected in {"forest":"纪念品 2 件","workkk":"槽5 · 打工第 8 天","delve":"最深 59.5 米",
                               "nowhere":"走过 310 步","detroit":"槽12 · 发现 7 个结局"}.items():
            self.assertIn(expected,results[game][30])
            self.assertNotIn(40,results[game])
        self.assertNotIn("secret", str(results))
        self.assertEqual(len(list((self.root/"saves/nowhere/40").iterdir())),1)

    def test_catalog_and_additional_snapshot_fields(self):
        names = {g["game"]: g["name"] for g in job.public_stats._activity_catalog(
            index_path=job.ROOT/"index.html", ritual_display_name="星轨塔罗", identity_games=frozenset())}
        names.update(tests="测试", kline_tea="K线茶话会")
        report = job._report({game: 1 for game in job.TITLES}, [], names, END-86400)
        self.assertEqual(len(report["games"]),33)  # 32 games and the combined tests row
        self.assertTrue(all(g["name"] and g["name"] != g["id"] for g in report["games"]))
        self.assertEqual([g["id"] for g in report["games"]],sorted(job.TITLES))
        life = annual_records.ai_life
        fixtures = {
            "bar": ("bar_save.json", {"reputation":71}, "酒吧口碑 71"),
            "memoria": ("progress.json", {"current_level":"2"}, "在第 2 关"),
            "candle": ("candle_save.json", {"format":1,"run_id":"x","pending":[],
                        "state":{"act":3,"recalls":[],"comment":"不要公开"}}, "看到第 3 幕"),
            "ai_life": ("save.json", {"format":life.SAVE_FORMAT,"version":life.SAVE_VERSION,
                        "upstream_commit":life.UPSTREAM_COMMIT,"summary":{"action_count":9}}, "行动 9 次"),
            "arcade": ("arcade_save.json", {"chips":28}, "持有 28 筹码"),
            "white_room": ("_ewr_save.json", {"total_inputs":16}, "输入 16 次"),
            "crucible_echoes": ("state.json", {"spin":21}, "旋转 21 次"),
            "imitator_td": ("random_imitator_td_save.json", {"turn":22}, "第 22 回合"),
            "jungle": ("save.json", dict(seed=1,turn=8,x=0,y=0,time=52,dirt=0,parasites=0,fever=0,
                       stats=dict(health=1,carb=1,fat=1,protein=1,water=1,energy=1,sanity=1),
                       bag={},camps={},used={},seen=[],wounds=[],dead=False,weather="",enemy=None),"生存第 3 天"),
        }
        self.save_file("memoria/30/level2/detective_save_l2.json",{})
        for game,(filename,data,label) in fixtures.items():
            with self.subTest(game=game):
                self.save_file(f"{game}/30/{filename}",data)
                self.assertEqual(annual_records._file(game,30,END),"存档快照 · 槽1 · "+label)
        self.save_file("bar/30/bar_lite_save.json",{"turn":8})
        self.assertIsNone(annual_records._file("bar",30,END))
        with sqlite3.connect(self.sessions) as db:
            db.execute("CREATE TABLE wake_runs(owner TEXT, active, updated, turn)")
            db.executemany("INSERT INTO wake_runs VALUES(?,?,?,?)",
                           [("30",1,END-1,15),("30",0,END-1,55),("30",1,END,93),("40",1,END-1,99)])
            self.assertEqual(annual_records._sessions(db,{30:1},START,END,"wake"),
                             {30:"存档快照 · 单局唤醒 15 次"})

    def test_duel_work_does_not_multiply_rooms_by_roster(self):
        # Give SQLite a composite (room_id,player_id) index as in Duel. An IN
        # lookup on both columns per room exhausts this VM step budget many times over.
        with sqlite3.connect(self.duel) as db:
            db.executescript("""
                CREATE TABLE rooms(room_id TEXT PRIMARY KEY,status,terminal_reason,terminal_at,
                    winner_player_id TEXT,result_json TEXT);
                CREATE TABLE room_participants(room_id,player_id TEXT,role,participant_kind,join_status,
                    PRIMARY KEY(room_id,player_id));
            """)
            for i in range(1,501):
                room = "R"+str(i).replace("0","A")
                db.execute("INSERT INTO rooms VALUES(?,'finished','game_result','2026-12-31T12:00:00Z',?,'{}')",
                           (room,str(i)))
                db.execute("INSERT INTO room_participants VALUES(?,?,'human','human','joined')",(room,str(i)))
            db.set_progress_handler(lambda: 1, 500_000)
            results = annual_records._duel(db,{i:0 for i in range(1,1001)},START,END,lambda *_:None)
            self.assertEqual(len(results),500)

    def test_founder_gold_uses_global_rank_in_preview_and_formal(self):
        self.main_games()
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE toy_users SET created_at='2025-01-01 00:00:00' WHERE id=21")
            # 21, 9, 96 accounts outside the preview and 16 precede machines 30 and 40.
            db.executemany("INSERT INTO toy_users(id,username,is_ai,created_at) VALUES(?,?,?,?)",
                           [(100+i, str(i), i%2, "2026-01-01 00:00:00") for i in range(96)])
        self.prepare_preview()
        self.build_preview(refresh=True, expand_bindings=True)
        for preview in (True, False):
            if not preview:
                self.collect(self.cutoff, END)
                self.generate()
                annual.datetime.now.return_value = datetime.fromtimestamp(END, stats.BJ)
            for rank, row in [(1, self.web(21,"report")), (100, self.mcp(30,"report")),
                              (101, self.mcp(40,"report",path=True))]:
                with self.subTest(preview=preview, rank=rank):
                    self.assertEqual("preview" in row, preview)
                    self.assertEqual(row["profile"]["rank"], rank)
                    self.assertLess(row["profile"]["category_rank"], 100)
                    founder = [b for b in row.get("badges", []) if b["name"] == "开服元老"]
                    self.assertEqual(founder, [dict(name="开服元老", gold=True,
                        reason=f"全站注册前 100 名，你是第 {rank} 位")] if rank <= 100 else [])

    def test_awards_catalog_submissions_and_pairs_across_freeze(self):
        from deeptalk.catalog import TOPICS
        from scripts.annual_titles import CATALOGS, PERSONALITY
        self.main_games()
        self.assertEqual(CATALOGS[0] - CATALOGS[1], {"aidep"})
        self.assertEqual(PERSONALITY, {"mbti","enneagram","twelve_affection","lbti","fwti","kuma","ipip_big_five"})
        when = from_bj("2026-10-02 16:00:00")
        with sqlite3.connect(self.sessions) as db:
            db.execute("DELETE FROM test_results")
            for uid in (21, 30, 40):
                games = CATALOGS[0] - ({"mbti"} if uid == 40 else set())
                db.executemany("INSERT INTO test_results VALUES(?,?,?)",
                    [(str(uid),g,when) for g in games | {"attribute","bdsmtest","unknown"}])
                db.execute("INSERT INTO test_results VALUES(?, 'dnd', ?)", (str(uid)+":4",when+1))
            db.executescript("""DROP TABLE deeptalk_rounds;
                CREATE TABLE deeptalk_rounds(id TEXT PRIMARY KEY,human_id,ai_id,sharing_mode,
                    topic_id,created_at,human_submitted,ai_submitted,human_answers);""")
            for i, topic in enumerate([*TOPICS, "couple_50", "couple_50"]):
                stamp = "2026-10-03T00:00:00Z"
                db.execute("INSERT INTO deeptalk_rounds VALUES(?,21,30,'single_ai',?,?,?,?, '答案勿传')",
                           (str(i),topic,stamp,stamp,stamp))
            db.executemany("INSERT INTO deeptalk_rounds VALUES(?,21,30,?,'couple_50',?,?,?, '答案勿传')", [
                ("shared","bound_shared",stamp,"2026-10-04T00:00:00Z",stamp),
                ("draft","single_ai",stamp,None,None),
                ("old","single_ai",None,"2026-09-29T00:00:00Z",stamp),
                ("future","single_ai",None,"2027-01-01T00:00:00+08:00",None)])
        self.prepare_preview()
        h, a = self.web(21,"report"), self.mcp(30,"report")
        def names(rows):
            return {b["name"] for b in rows}
        for row, role in ((h,0),(a,1)):
            self.assertEqual(row["highlights"]["mind"]["completed"], len(CATALOGS[role]))
            self.assertEqual(row["highlights"]["mind"]["peak"], len(CATALOGS[role]))
            self.assertTrue({"我比说明书更了解自己","人格拼图收藏家","再测最后一个","今晚不睡了",
                             "无话不谈","同一个问题，不同的我"} <= names(row["badges"]))
            self.assertFalse({"内心宇宙观测员","什么都想聊聊","把话聊开了"} & names(row["badges"]))
            gold = [b for b in row["badges"]+row["partners"][0]["badges"] if b.get("gold")]
            self.assertEqual([b["name"] for b in gold], ["开服元老"])
            self.assertEqual(row["badges"][0], gold[0])
            self.assertNotIn("答案勿传", str(row))
            self.assertNotIn("test_latest", str(row))
            self.assertIn(str(row["games"][0]["days"])+" 天", row["title_reason"])
        self.assertEqual(h["partners"][0]["badges"],a["partners"][0]["badges"])
        self.assertTrue({"双人实验室","无话不说","交换日记"} <= names(a["partners"][0]["badges"]))
        self.assertEqual(a["highlights"]["mind"]["submissions"], len(TOPICS)+3)
        self.collect(self.cutoff, END)
        self.generate()
        annual.datetime.now.return_value = datetime.fromtimestamp(END, stats.BJ)
        h, a = self.web(21,"report"), self.mcp(30,"report",path=True)
        self.assertEqual(h["partners"][0]["badges"], a["partners"][0]["badges"])
        marks = {b["name"]:b for b in a["badges"]+a["partners"][0]["badges"]}
        self.assertFalse({"交换日记","双人实验室","再测最后一个"} & marks.keys())
        for name, value in (("测试狂魔",len(CATALOGS[1])),("灵魂访谈家",1),("年度话痨",len(TOPICS)+3),
                            ("灵魂搭档",len(TOPICS)+2),("另一个我",len(CATALOGS[1]))):
            self.assertEqual(marks[name]["value"], value)
            self.assertTrue(marks[name]["gold"])
            self.assertFalse(marks[name]["tied"])
        second = self.mcp(40,"report")
        self.assertEqual(second["partners"][0]["badges"], h["partners"][1]["badges"])
        self.assertIn("内心宇宙观测员",names(second["badges"]))
        self.assertFalse({"人格拼图收藏家","我比说明书更了解自己","无话不说","灵魂搭档"} &
                         names(second["badges"]+second["partners"][0]["badges"]))

    def test_binding_hour_and_tea_actor(self):
        import kline_tea
        self.main_games()
        runtime = self.root / "kline"
        folder = runtime / "production"
        folder.mkdir(parents=True)
        stamp = from_bj("2026-10-01 13:00:00")
        with sqlite3.connect(folder/"analytics.sqlite") as db:
            db.execute("CREATE TABLE usage(actor,role,minute,active)")
            db.executemany("INSERT INTO usage VALUES(?,?,?,?)",[
                (kline_tea.actor_key(21),"human",stamp,1),
                (kline_tea.actor_key(30),"ai",stamp,1),
                (kline_tea.actor_key(30),"human",stamp+86400,1),
                (kline_tea.actor_key(30),"ai",stamp+86400,0)])
        with sqlite3.connect(self.sessions) as db:
            for uid, role in (("21","human"),("30","ai")):
                db.executemany("INSERT INTO game_activity_events VALUES(?,?,?,?,'play')",
                               [(stamp+i*86400,"bar",uid,role) for i in range(7)])
                db.executemany("INSERT INTO game_activity_events VALUES(?,?,?,?,'play')",
                               [(stamp-7200,"travel",uid,role), (stamp,"market",uid,role),
                                (stamp,"fishing",uid,role)])
        self.prepare_preview()
        with patch.dict(os.environ,KLINE_TEA_MODE=""):
            self.build_preview(refresh=True,kline_runtime=runtime)
        h = self.web(21, "report")
        pair = {b["name"]:b["reason"] for b in h["partners"][0]["badges"]}
        self.assertIn("7 天",pair["形影不离"])
        self.assertIn("兴趣相投",pair)
        self.assertIn("5 款",pair["游戏搭子"])  # bar, market, fishing, eco and tea, not travel
        self.assertIn("K线茶话会",[g["name"] for g in h["games"]])
        self.assertEqual(next(g["days"] for g in self.mcp(30,"report")["games"]
                              if g["name"]=="K线茶话会"),1)

    def archived(self):
        with sqlite3.connect(self.accounts) as db:
            return {uid: json.loads(report) for uid, report in db.execute(
                "SELECT user_id,report FROM annual_reports WHERE year=2026")}

    def preview_reports(self):
        with sqlite3.connect(self.snapshot) as db:
            obj = json.loads(db.execute("SELECT payload FROM snapshot").fetchone()[0])
        return {21: obj["human"], **{row["ai_id"]: row["ai"] for row in obj["bindings"]}}

    def test_tea_days_and_hour_badges(self):
        from kline_tea import actor_key
        self.main_games()
        root = self.root/"tea"
        folder = root/"production"
        folder.mkdir(parents=True)
        analytics = folder/"analytics.sqlite"
        first = from_bj("2026-01-01")
        oct1 = from_bj("2026-10-01")
        with sqlite3.connect(analytics) as db:
            db.execute("CREATE TABLE usage(minute INTEGER, actor TEXT, role TEXT, active INTEGER)")
            db.executemany("INSERT INTO usage VALUES(?,?,?,?)", [
                (minute, actor_key(9), "ai", 1)
                for minute in (first-60, first, oct1, oct1+60, END-60, END, END-61)])
            db.executemany("INSERT INTO usage VALUES(?,?,?,?)", [
                (oct1+86400,actor_key(9),"human",1), (oct1+86400,actor_key(9),"ai",0),
                (oct1+86400,actor_key(21),"human",1), (oct1,actor_key(40),"human",1)])
        with sqlite3.connect(self.sessions) as db:
            db.executemany("INSERT INTO game_activity_events VALUES(?,'kline_tea','9','ai','play')",
                           [(oct1+d*86400+h*3600,) for d in range(3) for h in (0,4,5,7)])
        self.collect(START, END)
        with patch.dict(os.environ, KLINE_TEA_MODE="preview"):
            annual_records.tea_days(self.accounts, {9:1}, first, END, self.fail, runtime=root, review=False)
        with self.assertLogs(level="WARNING"):
            annual_records.tea_days(self.accounts, {9:1}, first, END, self.fail,
                                    runtime=self.root/"absent", review=False)
        self.assertFalse((self.root/"absent").exists())
        before = analytics.read_bytes()
        job.generate(self.accounts,self.sessions,self.stats,self.key,2026,now=END,duel=self.duel,
                     tarot=self.tarot,kline_runtime=root)
        self.assertEqual(analytics.read_bytes(), before)
        reports = self.archived()
        ai = reports[9]
        self.assertEqual((ai["title"],ai["game_count"],ai["active_days"]),("K线品茶师",1,5))
        self.assertEqual(ai["months"][1],dict(month=10,active_days=3,top="K线茶话会",days=3))
        self.assertEqual(ai["games"][0]["days"],5)
        self.assertEqual({b["name"] for b in ai["badges"] if "3 天在" in b["reason"]},
                         {"凌晨的常客","早起的鸟儿"})
        self.assertIn("K线茶话会",ai["moment"])
        self.assertEqual([g["days"] for g in reports[21]["games"] if g["id"]=="kline_tea"],[1])
        for uid in (30, 40):
            self.assertNotIn("kline_tea", str(reports[uid]))

    def test_tea_private_roster_and_formal_separation(self):
        import kline_tea
        self.main_games()
        self.prepare_preview()
        root = self.root/"private-tea"
        folder = root/"review"
        folder.mkdir(parents=True)
        gate = kline_tea.preview
        with sqlite3.connect(self.accounts) as db:
            db.execute("UPDATE toy_users SET is_admin=1 WHERE id IN (21,30,40)")
        with patch.object(gate,"RUNTIME",root), patch.object(gate,"config",return_value=(21,b"x"*32)) as grant:
            actors = {uid:gate.roster(server,uid)["actor"] for uid in (21,30,40)}
            with sqlite3.connect(folder/"analytics.sqlite") as db:
                db.execute("CREATE TABLE usage(minute INTEGER, actor TEXT, role TEXT, active INTEGER)")
                db.executemany("INSERT INTO usage VALUES(?,?,?,1)", [
                    (self.cutoff-60,actors[30],"ai"), (self.cutoff,actors[30],"ai"),
                    (self.cutoff-86400,actors[30],"human"), (self.cutoff-86400,actors[40],"ai"),
                    (self.cutoff-86400,kline_tea.actor_key(21),"human")])
            with sqlite3.connect(self.accounts) as db:
                db.execute("UPDATE toy_users SET is_admin=0 WHERE id=40")
            self.build_preview(refresh=True,expand_bindings=True,kline_review=True)
            reports = self.preview_reports()
            self.assertEqual([g["days"] for g in reports[30]["games"] if g["id"]=="kline_tea"],[1])
            for uid in (21, 40, 9):
                self.assertNotIn("kline_tea",str(reports[uid]))
            with self.assertRaises(ValueError):
                self.build_preview(refresh=True,kline_review=True,kline_runtime=root)
            grant.return_value = (16,b"x"*32)
            self.build_preview(refresh=True,kline_review=True)
            self.assertNotIn("kline_tea",str(self.preview_reports()))
            grant.reset_mock()
            self.collect(self.cutoff, END)
            self.generate()
            grant.assert_not_called()
            self.assertNotIn("kline_tea",str(self.archived()))

    def test_tea_web_activity_and_old_signals_share_a_day(self):
        tea = self.root / "tea.sqlite"
        first = from_bj("2026-10-02")
        with sqlite3.connect(tea) as db:
            db.execute("CREATE TABLE usage(minute, actor, role, cmd, feature, active)")
            db.execute("CREATE TABLE web_activity(first_minute, last_minute, actor, feature)")
            db.executemany("INSERT INTO usage VALUES(?,?,?,?,?,1)", [
                (first, "h", "human", "web.move", ""),
                (first+86400, "h", "human", "web.status", ""),
                (first, "a", "ai", "game_move", "")])
            db.executemany("INSERT INTO web_activity VALUES(?,?,?,?)", [
                (first, first+60, "h", ""), (first+60, first+120, "h", "notes"),
                (first+172800, first+172920, "h", ""), (first, first, "a", "")])
        seen = []
        annual_records._tea_usage(tea, {("h","human"):21, ("a","ai"):30}, first, first+172860,
                                  lambda uid, game, at: seen.append((uid, game, at)))
        self.assertCountEqual(seen, [(21,"kline_tea",first+120),(21,"kline_tea",first+172800),
                                     (30,"kline_tea",first)])

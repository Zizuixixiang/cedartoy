"""All users and saves are disposable. Real worker tests require a network namespace."""
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from tests_toy.tarot_server_test_bootstrap import install_missing_optional_game_stubs
install_missing_optional_game_stubs()
import server
import kline_tea as tea
from kline_tea import stats, feedback
from kline_tea.prepare import prepare
from tests_toy import test_jungle_author_stats as harness


class Gate(unittest.TestCase):
    def test_discovery_switch(self):
        from tests_toy.test_list_games import ListGamesTests
        with patch.object(tea, "enabled", return_value=False):
            original = ListGamesTests.homepage_names()
            self.assertNotIn(tea.GAME, original)
        with patch.object(tea, "enabled", return_value=True):
            self.assertEqual(ListGamesTests.homepage_names(), {**original, tea.GAME: "K线茶话会"})
            self.assertEqual(server._tool_list_games().count("kline_tea·K线茶话会"), 1)

    @patch.object(tea, "APPROVED", None)
    def test_disabled(self):
        with patch.dict(os.environ, {"KLINE_TEA_MODE": "production", "KLINE_TEA_RUNTIME": "/unused"}):
            self.assertFalse(tea.enabled())
            self.assertNotIn(tea.GAME, server._tool_list_games())
            with self.assertRaises(server._McpError):
                server._tool_get_guide({"game": tea.GAME})
            with self.assertRaises(server._McpError):
                server._tool_play({"game": tea.GAME, "action": "game_start"})


class WorkerCase(unittest.TestCase):
    http = harness.JungleAuthorStats.call
    mode = "review"

    @classmethod
    def setUpClass(cls):
        production = cls.mode == "production"
        source = os.getenv("KLINE_TEST_PRODUCTION_SOURCE" if production else "KLINE_TEST_SOURCE")
        market = os.getenv("KLINE_TEST_MARKET_DIR") if production else None
        if not source or not os.getenv("KLINE_TEST_NODE") or (production and not market):
            raise unittest.SkipTest("set isolated test source, Node and production market if applicable")
        if any(name != 'lo' for _, name in socket.if_nameindex()):
            raise RuntimeError("Run in a network namespace with loopback only")
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.release = Path(temp.name) / "release"
        cls.node = os.environ["KLINE_TEST_NODE"]
        prepare(Path(source), cls.release, cls.node, cls.mode, Path(market) if market else None)

    def setUp(self):
        harness.JungleAuthorStats.setUp(self)
        self.marker = self.db.parent / "feedback-write"
        self.stack.enter_context(patch.object(tea.preview, "FEEDBACK_WRITE", self.marker))
        self.runtime = self.db.parent / "run"
        self.runtime.mkdir(mode=0o700)
        self.stack.enter_context(patch.dict(os.environ, {
            "KLINE_TEA_RUNTIME":str(self.runtime), "KLINE_TEA_MODE":self.mode,
            "KLINE_TEA_AUTHOR_USER_IDS":"11,13", "KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS":"11"}))
        for name in ("_auto_migrate_legacy_account_saves", "_play_announcements", "_feedback_unread_reminder",
                     "_mcp_forced_announcement", "_anti_addiction_context"):
            self.stack.enter_context(patch.object(server, name, return_value=None))
        with server._db_connect() as db:
            db.executescript("""
                CREATE TABLE user_bindings(id INTEGER PRIMARY KEY AUTOINCREMENT,human_user_id INTEGER,
                                           ai_user_id INTEGER,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
                INSERT INTO toy_users(id,username,is_ai) VALUES(15,'SecondAI',1),(16,'ThirdAI',1);
                INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,13),(11,15),(14,16);
            """)
            for row in db.execute("SELECT * FROM toy_users WHERE id>14").fetchall():
                self.tokens[row["id"]] = server._issue_initial_account_token_in_transaction(db,dict(row))
        self.start_worker()

    def private_preview(self):
        self.stop_worker()
        self.runtime = self.db.parent / "preview"
        self.runtime.mkdir(mode=0o700)
        self.authors = self.db.parent / "authors"
        self.stack.enter_context(patch.object(tea.preview, "AUTHORS", self.authors))
        self.config = self.db.parent / "gate"
        self.config.write_text(f"11 {os.urandom(32).hex()}\n")
        self.config.chmod(0o600)
        self.stack.enter_context(patch.object(tea.preview, "CONFIG", self.config))
        self.stack.enter_context(patch.object(tea.preview, "RUNTIME", self.runtime))
        self.stack.enter_context(patch.dict(os.environ, {
            "KLINE_TEA_MODE":"preview", "KLINE_TEA_RUNTIME":"",
            "KLINE_TEA_AUTHOR_USER_IDS":"", "KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS":""}))
        with server._db_connect() as db:
            db.execute("ALTER TABLE toy_users ADD COLUMN deletion_requested_at_epoch INTEGER")
            db.execute("ALTER TABLE toy_users ADD COLUMN scheduled_delete_at_epoch INTEGER")
            db.execute("UPDATE toy_users SET is_admin=1 WHERE id IN (11,13,16)")
        self.start_worker()

    def invite_authors(self):
        with server._db_connect() as db:
            db.execute("UPDATE toy_users SET is_admin=0 WHERE id=16")
        self.authors.write_bytes(b"14 16\n")
        self.authors.chmod(0o600)

    def start_worker(self):
        self.proc = subprocess.Popen([
            self.node, "--permission", "--allow-fs-read="+str(tea.ROOT),
            "--allow-fs-read="+str(self.release), "--allow-fs-read="+str(self.runtime),
            "--allow-fs-write="+str(self.runtime), str(tea.ROOT / "service.mjs")
        ], env={"KLINE_TEA_RELEASE": str(self.release), "KLINE_TEA_MODE":self.mode,
                "KLINE_TEA_RUNTIME": str(self.runtime),
                "KLINE_PREVIEW_WORKER": "1" if tea.preview.selected() else "0"})
        self.addCleanup(self.stop_worker)
        # Slow CI or a concurrent browser run can delay the first SQLite migration.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self.fail("service startup failed")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(.25)
                try:
                    probe.connect(str(self.runtime / "game.sock"))
                except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
                    time.sleep(.05)
                else:
                    return
        self.fail("worker socket was not ready within 30 seconds")

    def stop_worker(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=5)

    def rpc(self, action, params=None, who=13, *, path=False, ok=True, content=False):
        token = self.tokens.get(who, "")
        tool = action if action in ("list_games","get_guide") else "play"
        args = {} if tool == "list_games" else {"game":tea.GAME}
        if tool == "play":
            args.update(action=action,params=params or {})
        data=server._handle_root_mcp({"jsonrpc":"2.0","id":1,"method":"tools/call",
            "params":{"name":tool,"arguments":args}},**({"path_token":token} if path else {"bearer_token":token}))
        result=data["result"]
        text=result["content"][0]["text"]
        self.assertEqual(not result["isError"],ok,text[:120] if result["isError"] else action)
        if content:
            return result["content"]
        return json.loads(text) if ok and tool!="list_games" else text

    def web(self,path,body=None,who=11,code=200,**extra):
        args=dict(path=path,**extra)
        if body is not None:
            args["body"]=body
        status,value=self.http(tea.PAGE+"game",who,args)
        self.assertEqual(status,code,str(value)[:100] if status!=code else path)
        return value


class Integration(WorkerCase):
    def test_roles_sharing_and_rebind(self):
        self.assertIn(tea.GAME,self.rpc("list_games"))
        self.assertIn("tea_scene",self.rpc("get_guide",path=True)["guide"])
        self.assertIn('sandbox',self.http(tea.PAGE,method="GET")[1].decode())
        self.web("/api/profiles",who=13,code=403)
        self.web("/api/profiles",who=None,code=401)
        roster=self.web("/api/profiles")["profiles"]
        self.assertEqual(len(roster),2)
        other=self.web("/api/profiles",who=14)["profiles"][0]["id"]
        first=self.rpc("player_profiles",path=True)["profile"]["id"]
        self.assertNotEqual(first,other)
        self.web("/api/solo/watch?profile_id="+other,code=400)
        self.web("/api/solo/agent",{"action":"new"},code=400)
        self.web("/api/profiles",{"action":"create","name":"Fake"},code=400)
        self.web("/api/tea-social",{"action":"settings","target_profile_id":first,
                 "settings":{"share_agent_solo_rounds":True}},code=400)
        for path in ("/api/history-archive","/api/tea-meter","/tea-meter","/mcp","/?tea_art=test"):
            self.web(path,code=400)
        self.rpc("player_profiles",{"action":"create","name":"Bad"},ok=False)
        self.rpc("tea_scene",{"op":"tea_notes","args":{"profile_id":first,"action":"list"}},15,ok=False)
        game=self.rpc("game_start",{"mode":"agent_solo","trading_days":15})
        move={**game["nextMove"]["arguments"],"action":"skip"}
        self.rpc("game_move",move,15,ok=False)
        self.rpc("game_move",move,16,ok=False)
        self.rpc("game_review",{"mode":"agent_solo","target_profile_id":first},15,ok=False)
        self.assertEqual(self.web("/api/solo/watch?profile_id="+first)["round"],game["round"])
        with server._db_connect() as db:
            db.execute("DELETE FROM user_bindings WHERE ai_user_id=13")
        self.web("/api/solo/watch?profile_id="+first,code=400)
        self.rpc("game_move",move,ok=False)
        self.rpc("game_start",{"mode":"sync"},ok=False)
        personal=self.rpc("game_start",{"mode":"agent_solo"})
        self.assertNotEqual(personal["round"],game["round"])
        with server._db_connect() as db:
            db.execute("INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(14,13)")
        self.assertNotEqual(self.rpc("player_profiles")["profile"]["id"],first)
        self.rpc("game_move",move,ok=False)
        with server._db_connect() as db:
            db.execute("INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,13)")
        self.rpc("game_state",ok=False)

    def test_rounds_persistence(self):
        start=dict(mode="agent_solo",trading_days=15)
        game=self.rpc("game_start",start)
        self.assertEqual(self.rpc("game_start",start)["round"],game["round"])
        first=game["round"]
        move={**game["nextMove"]["arguments"],"action":"skip"}
        self.rpc("game_move",move)
        self.rpc("game_move",move)
        self.stop_worker()
        self.start_worker()
        self.rpc("game_move",move,ok=False)
        state=self.rpc("game_state",{"mode":"agent_solo","detail":"full"})
        self.assertEqual(state["round"],first)
        for _ in range(14):
            state=self.rpc("game_move",{**state["nextMove"]["arguments"],"action":"skip"},path=True)
        self.rpc("game_review",{"mode":"agent_solo","round":first})
        one=self.web("/api/solo",{"action":"new","turns":15})
        self.web("/api/solo",{"action":"new","turns":15})
        for turn in range(1,16):
            self.web("/api/solo",dict(round=one["round"],turn=turn,action="skip"))
        for _ in range(3):
            self.web("/api/solo")
        self.web("/api/replays?kind=solo&all=1",intent="gallery")
        for agent,mode in [(13,"sync"),(15,"independent")]:
            g=self.rpc("game_start",dict(mode=mode,trading_days=15),agent)
            profile=self.rpc("player_profiles",who=agent)["profile"]["id"]
            self.assertEqual(self.web("/api/player/v3?profile_id="+profile)["round"],g["round"])
        tables = self.rpc("stats")
        self.assertEqual([row[1] for row in tables["按玩法"][1:]], [1]*4)
        self.assertEqual(tables["按局长"][1][1:4], [4,"100.0%",2])
        calls = {r[0]:r[1] for r in tables["小机 MCP 通信（UTF-8）"][2:]}
        self.assertEqual(calls["game_move"],15)
        self.assertFalse(any(cmd.startswith("web.") for cmd in calls))
        self.assertEqual(tables["功能使用情况"][4][1], 1)
        self.assertEqual(self.rpc("stats", {"mode":"human_solo"})["小机 MCP 通信（UTF-8）"][1][1], 0)
        with stats.report_db(server) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM usage WHERE role='human'").fetchone()[0], 0)
            self.assertEqual([r[0] for r in db.execute("SELECT feature FROM web_activity ORDER BY feature")],
                             ["", "gallery"])
        self.assertNotIn(first,str(tables))
        for mode, cmd in [("agent_solo", "game_move"),
                          ("sync", "game_start"), ("independent", "game_start")]:
            selected = self.rpc("stats", {"mode":mode})["小机 MCP 通信（UTF-8）"][2:]
            counts = {row[0]: row[1] for row in selected}
            self.assertEqual(counts[cmd], 15 if cmd.endswith("move") else 1)
            self.assertNotIn("player_profiles", counts)
        self.assertIn("player_profiles", calls)

    def test_management_visibility_by_credential(self):
        for path in (False, True):
            credentials = {"path_token" if path else "bearer_token": self.tokens[15]}
            tools = server._handle_root_mcp({"jsonrpc":"2.0","method":"tools/list","id":1},
                                            **credentials)["result"]["tools"]
            play = next(t for t in tools if t["name"] == "play")
            games = self.rpc("list_games", who=15, path=path)
            self.assertIn(tea.GAME, games)
            guide = self.rpc("get_guide", who=15, path=path)["guide"]
            self.assertIn('"action":"feedback"', guide)  # Nested player submission.
            self.assertIn('action="my_feedback"', guide)
            surfaces = [games, guide, str(play), str(self.rpc("player_profiles", who=15, path=path))]
            for action in ("stats", "feedback", "feedback_reply", "feedback_close"):
                denied = self.rpc(action, {"player_id":13}, who=15, path=path, ok=False)
                self.assertIn("权限" if action != "stats" else "授权", denied)
                surfaces.append(denied)
            for value in surfaces:
                for name in ('action="stats"', 'action="feedback"', "feedback_reply", "feedback_close", "can_reply"):
                    self.assertNotIn(name, value)
            self.assertFalse({"stats","feedback_reply","feedback_close"} & {t["name"] for t in tools})
            stats_only = self.rpc("get_guide", path=path)["guide"]
            self.assertIn('action="stats"', stats_only)
            self.assertNotIn('action="feedback"', stats_only)
            self.assertNotIn("feedback_reply", stats_only)

    def test_one_agent_compact_report(self):
        from datetime import datetime
        clock = self.stack.enter_context(patch.object(stats, "time"))
        clock.time.return_value = datetime(2026, 12, 30, 12, tzinfo=stats.BJ).timestamp()
        stamp = int(datetime(2026, 12, 26, tzinfo=stats.BJ).timestamp())
        with sqlite3.connect(self.runtime / "review/analytics.sqlite") as db:
            for cmd, size in (("player_profiles",300), ("tea_board.feedback",172)):
                db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (stamp,"single-secret","ai",cmd,"",3,size,0,"unlinked",""))
        query = dict(start_date="2026-12-24", end_date="2026-12-30")
        web = self.http(stats.STATS,11,query)[1]
        csv = self.http(stats.CSV,11,query)[1].decode("utf-8-sig")
        self.assertEqual(web["communication"], dict(calls=6, addressed=0, rounds=0, per_round=None,
                                                    bytes_per_call=78.7, bytes=472))
        self.assertEqual(web["tables"][5]["rows"], [
            ["player_profiles",3,100,300,None], ["tea_board.feedback",3,57.3,172,None]])
        report = self.rpc("stats", query)
        self.assertEqual(self.rpc("stats", dict(query, range="custom", mode="all"), path=True), report)
        self.assertEqual(self.rpc("stats"), report)
        self.assertEqual(report["北京时间"], list(query.values()))
        self.assertEqual(report["玩家统计"][1:], [[role,0,0,"—","—"] for role in ("人类","小机","合计")])
        self.assertEqual(report["小机 MCP 通信（UTF-8）"][1:], [
            ["合计",6,0,"—",78.7,472], ["player_profiles",3,0,"—",100,300], ["tea_board.feedback",3,0,"—",57.3,172]])
        for row in report["小机 MCP 通信（UTF-8）"]:
            self.assertIn(",".join(map(str, row)), csv)
        for hidden in ("每日游玩","rounds_by_tool","eligible","addressed","summary","note","single-secret"):
            self.assertNotIn(hidden, str(report))
        self.assertNotIn("single-secret", str(web)+csv)

    def test_grants_and_feedback(self):
        self.assertEqual(self.http(stats.ACCESS)[1],{"allowed":True,"feedback":True,"stats":True,"handle":True})
        self.assertEqual(self.http(stats.STATS,13)[0],403)
        self.assertEqual(self.http(stats.STATS,14)[0],403)
        self.rpc("stats",who=15,ok=False)
        self.assertNotIn('action="stats"',self.rpc("get_guide",who=15)["guide"])
        guide = self.rpc("get_guide")["guide"]
        self.assertIn('action="stats"', guide)
        self.assertIn("小机 MCP", guide)
        self.assertNotIn("unlinked", guide)
        self.rpc("stats",{"profile_id":"ignored"},ok=False)
        self.rpc("feedback",ok=False)
        for _ in range(2):
            self.web("/api/tea-social",dict(action="board",board_action="feedback",body="Web意见",client_id="web1"))
            self.rpc("tea_scene",dict(op="tea_board",args=dict(action="feedback",body="AI意见",client_id="ai1")))
        self.web("/api/tea-social",dict(action="board",board_action="post",body="普通闲话"))
        self.rpc("tea_scene",dict(op="tea_notes",args=dict(action="create",body="个人笔记内容",title="test")))
        rows=self.http(stats.FEEDBACK,12)[1]["items"]
        self.assertEqual({r["body"] for r in rows},{"Web意见","AI意见"})
        self.assertEqual(len(rows),2)
        self.assertTrue(all(set(r)=={"updated","body","replies","closed","status"} for r in rows))
        self.assertEqual(self.http(stats.FEEDBACK,11,{"action":"delete"})[0],400)
        for data in [str(self.rpc("stats",path=True)),self.http(stats.CSV,12)[1].decode()]:
            for secret in ("Web意见","AI意见","个人笔记内容","普通闲话","FixtureAuthor"):
                self.assertNotIn(secret,data)
        with patch.dict(os.environ,{"KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS":""}):
            self.assertEqual(self.http(stats.FEEDBACK,11)[0],403)
            self.assertEqual(self.http(stats.FEEDBACK,12)[0],200)
            self.assertEqual(self.http(stats.CSV,11)[0],200)
        with patch.dict(os.environ,{"KLINE_TEA_AUTHOR_USER_IDS":""}):
            self.rpc("stats",ok=False)
            self.assertFalse(self.http(stats.ACCESS)[1]["stats"])

    def test_beijing_cohorts_usage_and_stalled_rounds(self):
        from datetime import datetime
        now = int(datetime(2026, 10, 12, 10, tzinfo=stats.BJ).timestamp())
        base = int(datetime(2026, 10, 3, 0, 1, tzinfo=stats.BJ).timestamp())
        with sqlite3.connect(self.runtime / "review/analytics.sqlite") as db:
            def visit(day, actor, role="human", cmd="web.move", feature="", active=1):
                db.execute("INSERT INTO usage VALUES(?,?,?,?,?,1,12,?,?,?)",
                           (base+day*86400, actor, role, cmd, feature, active,
                            ("unlinked" if not active else "agent_solo" if role=="ai" else "human_solo"),
                            "round-"+actor if active else ""))
            visit(-1, "a")
            visit(0, "a")
            visit(0, "b")
            visit(0, "b", cmd="web.review", feature="review")
            visit(0, "ignored", cmd="web.feedback", active=0)
            visit(0, "c", "ai", "game_move")
            visit(1, "a")
            visit(1, "x")
            visit(7, "b")
            visit(7, "x")
            visit(8, "b")
            visit(9, "b")
            for key, owner, done, elapsed in [("u","a",0,7),("v","b",0,8),("w","a",1,8),("z","a",0,6)]:
                db.execute("INSERT INTO rounds VALUES(?,?,?,?,?,?,?,?)",
                           (key,owner,"human_solo",15,base,now-elapsed*86400,5,done))
            data = stats.aggregate(db, "all", now)
            tables = data["tables"]
            self.assertEqual(stats.mcp_report(data)["连续 7 天未推进"], [["局长（天）","已走天数","未完成局数"],[15,5,2]])
            daily = {r[0]:r[1:] for r in tables[0]["rows"]}
            self.assertEqual(daily["2026-10-03"],[2,1,"1 / 50.0%","1 / 50.0%",1,1,stats.SMALL,stats.SMALL])
            self.assertIsNone(daily["2026-10-11"][2])
            self.assertEqual(tables[3]["rows"], [[15,5,2]])
            self.assertEqual(tables[4]["rows"][0],["复盘",1,"25.0%"])
            calls = {r[0]:r[1:] for r in tables[5]["rows"]}
            self.assertEqual(set(calls), {"game_move"})
            self.assertEqual(calls["game_move"], [1,12,12,stats.SMALL])
            db.execute("UPDATE rounds SET advanced=? WHERE done=0",(now,))
            self.assertEqual(stats.aggregate(db,"all",now)["tables"][3]["rows"],[])
            db.executemany("INSERT INTO feedback(key,submitted,body) VALUES(?,?,?)",[(str(i),int(time.time())-i,str(i)) for i in range(12)])
            second = feedback.listing(db, {"page":2})
            self.assertEqual([x["body"] for x in second["items"]],["10","11"])
        with patch.dict(os.environ, KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS="13"):
            self.assertEqual([x["body"] for x in self.rpc("feedback", {"page":2})["items"]], ["10","11"])

    def test_only_active_use_and_sharing_grants(self):
        self.rpc("tea_scene", {"op":"tea_notes"})
        self.rpc("player_profiles")
        self.web("/api/solo")
        self.web("/api/replays?kind=solo&all=1")
        tables = self.rpc("stats")
        self.assertEqual([r[1:3] for r in tables["玩家统计"][1:]], [[0,0]]*3)
        self.assertEqual(tables["功能使用情况"][3], ["个人笔记",0,"—"])
        self.rpc("tea_scene", {"op":"tea_notes","args":{"action":"list"}})
        self.assertEqual(self.rpc("stats")["功能使用情况"][3][1],1)
        self.rpc("stats",who=11,ok=False)
        self.assertEqual(self.http(stats.FEEDBACK, 13)[0],403)
        self.assertEqual(self.http(stats.FEEDBACK, 14)[0],403)
        self.assertEqual(self.http(stats.STATS, None)[0],401)
        self.assertEqual(self.http(stats.ACCESS, 11, {"id":12})[0],400)
        self.assertEqual(self.http(tea.PAGE+"game", 11, {"path":"/api/profiles","role":"ai"})[0],400)
        first = self.rpc("player_profiles")["profile"]["id"]
        def change(value):
            self.rpc("tea_scene", {"op":"tea_marker_style","args":{"sharing":{"share_agent_solo_rounds":value}}})
        change(True)
        self.rpc("game_review", {"mode":"agent_solo","target_profile_id":first},15)
        self.rpc("game_review", {"mode":"agent_solo","target_profile_id":first},16,ok=False)
        change(False)
        self.rpc("game_review", {"mode":"agent_solo","target_profile_id":first},15,ok=False)
        with server._db_connect() as db:
            db.execute("DELETE FROM user_bindings WHERE human_user_id=11")
        self.assertEqual(self.web("/api/profiles")["profiles"],[])
        self.assertTrue(self.web("/api/solo",{"action":"new","turns":15})["round"])
        with server._db_connect() as db:
            db.execute("INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,13)")
        self.assertNotEqual(self.rpc("player_profiles")["profile"]["id"],first)

    def test_web_activity_without_request_metrics(self):
        for _ in range(2):
            self.web("/api/profiles")
            self.web("/api/tea-social", dict(action="board", board_action="post", body="普通闲话"))
            self.web("/api/tea-social", dict(action="board", board_action="feedback",
                                             body="网页意见", client_id="same"))
        self.assertEqual(len(self.web("/api/my-feedback")["items"]), 1)
        self.assertEqual(self.rpc("stats")["玩家统计"][3][1], 0)
        profile = self.web("/api/profiles")["profiles"][0]["id"]
        notes = "/api/tea-notes?profile_id=" + profile
        self.web(notes, intent="notes")
        self.assertEqual(self.rpc("stats")["功能使用情况"][3][1], 1)
        for _ in range(2):
            self.web(notes, intent="notes")
            self.web("/api/replays?kind=solo&all=1", intent="gallery")
            self.web("/api/replays?kind=solo&all=1", intent="review")
            self.web("/api/replays?kind=solo&all=1", intent="training")
        report = self.rpc("stats")
        self.assertEqual(report["玩家统计"][1][1:3], [1, 1])
        self.assertEqual(report["小机 MCP 通信（UTF-8）"][1][1], 0)
        self.assertEqual([r[1:] for r in report["功能使用情况"][1:5]], [[1,"100.0%"]]*4)
        self.assertEqual(report["功能使用情况"][5], ["连续委托","—","—"])
        self.assertNotIn("普通闲话", str(report))
        self.assertNotIn("网页意见", str(report))
        with stats.report_db(server) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM usage").fetchone()[0], 0)
            self.assertEqual([r[0] for r in db.execute("SELECT feature FROM web_activity ORDER BY feature")],
                             ["gallery", "notes", "review", "training"])

    def test_duel_both_sides_and_text_bytes(self):
        for agent, mode in [(13, "sync"), (15, "independent")]:
            profile = self.rpc("player_profiles", who=agent)["profile"]["id"]
            web = "/api/player/v3?profile_id=" + profile
            board = self.rpc("game_start", {"mode":mode,"trading_days":15},agent)
            live_round = self.web(web)["round"]
            for day in range(1,16):
                self.web(web,dict(round=live_round,turn=day,action="skip"))
                board = self.rpc("game_move",{**board["nextMove"]["arguments"],"action":"skip"},agent)
        report = self.rpc("stats")
        self.assertEqual([(r[0],r[3]) for r in report["按玩法"][1:]], [("一起翻",1),("结算见",1)])
        calls = {r[0]:r[1:] for r in report["小机 MCP 通信（UTF-8）"][2:]}
        count, rounds, per_round, average, size = calls["game_move"]
        self.assertEqual((count,rounds,per_round),(30,2,15))
        self.assertGreater(size,0)
        self.assertEqual(round(size/count,1),average)
        self.assertNotIn("web.move", calls)

    def test_gateway_boundaries(self):
        self.rpc("game_state", {"token":"not-a-credential"},ok=False)
        self.web("/api/solo",{"action":"new","turns":7},code=400)
        for route in ("mcp","tea-meter","api/history-archive","api/agent","game?token=fake"):
            self.assertEqual(self.http(tea.PAGE+route)[0],404)
        self.assertEqual(self.http(tea.PAGE+"game",headers={"Origin":"https://wrong.invalid"})[0],403)
        self.assertEqual(self.http(stats.CSV,14)[0],403)
        self.assertEqual(self.http(stats.FEEDBACK,12,method="GET")[0],404)
        self.assertNotIn('action="stats"', self.rpc("get_guide",who=11)["guide"])
        # A binding may disappear while a long request waits for the other seat.
        account = {"id":13,"is_ai":1}
        before = tea.identity(server,account)
        with patch.object(tea,"identity",side_effect=[before,dict(before,solo=True)]):
            with self.assertRaisesRegex(server._McpError,"绑定已变化"):
                tea.call(server,account,dict(tool="player_profiles",args={}))

    def test_empty_author_lists(self):
        self.marker.touch(mode=0o600)  # No effect outside private preview.
        self.web("/api/tea-social", dict(action="board", board_action="feedback",
                                         body="测试意见", client_id="initial"), 14)
        item = self.http(stats.FEEDBACK)[1]["items"][0]
        with server._db_connect() as db:
            db.execute("UPDATE toy_users SET is_admin=1 WHERE id=13")
        with patch.dict(os.environ, {"KLINE_TEA_AUTHOR_USER_IDS":"",
                                     "KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS":""}):
            with patch.dict(os.environ, {"KLINE_TEA_MODE":"production"}):
                for uid in (12, 13):
                    self.assertEqual(feedback.grants(server, dict(id=uid, is_ai=uid == 13)), (True, False))
            access = self.http(stats.ACCESS,12)[1]
            self.assertEqual(access, dict(allowed=True, stats=True, feedback=True, handle=False))
            for path in (stats.STATS, stats.CSV, stats.FEEDBACK):
                self.assertEqual(self.http(path,12)[0],200)
                self.assertEqual(self.http(path,13)[0],403)
                self.assertEqual(self.http(path,11)[0],403)  # bound to the AI admin
            self.assertEqual(self.http(stats.ACCESS,11)[0],403)
            self.assertEqual(self.http(stats.ACCESS,14)[0],403)
            self.assertIn("玩家统计",self.rpc("stats",path=True))
            guide = self.rpc("get_guide")["guide"]
            self.assertIn('action="feedback"', guide)
            self.assertIn("只读", guide)
            readonly = self.rpc("feedback")["items"][0]
            for field in ("feedback_reply", "feedback_close", "revision", "can_reply", "ref"):
                self.assertNotIn(field, guide)
                self.assertNotIn(field, readonly)
            self.assertNotIn("ref",self.http(stats.FEEDBACK,12)[1]["items"][0])
            for action in ("reply","close"):
                params = dict(ref=item["ref"], revision=0, client_id=action)
                if action == "reply":
                    params["body"] = "禁止写入"
                self.assertEqual(self.http(stats.FEEDBACK,12,dict(params,action=action))[0],403)
                self.rpc("feedback_"+action,params,ok=False)
            for action in ("stats","feedback"):
                self.rpc(action,who=15,ok=False)
            self.assertEqual(self.web("/api/my-feedback",who=14)["items"][0]["status"],"待回复")

    def test_guestbook_workflow_and_revocation(self):
        self.web("/api/tea-social", dict(action="board", board_action="feedback", body="来自玩家", client_id="client"),14)
        self.web("/api/tea-social", dict(action="board", board_action="feedback", body="不同正文", client_id="client"),14,400)
        self.rpc("tea_scene", dict(op="tea_board", args=dict(action="feedback", body="来自小机",client_id="ai")),15)
        self.assertEqual(self.web("/api/my-feedback")["items"], [])
        self.assertEqual(self.rpc("my_feedback",who=16)["items"], [])
        self.assertEqual(self.http(stats.FEEDBACK,14)[0],403)
        self.assertNotIn("feedback_reply",self.rpc("get_guide")["guide"])
        with patch.dict(os.environ, {"WAKE_AUTHOR_USER_IDS":"14,16", "KLINE_TEA_FEEDBACK_USER_IDS":"14,16"}):
            self.assertEqual(self.http(stats.FEEDBACK,14)[0],403)
            self.rpc("feedback",who=16,ok=False)
        with patch.dict(os.environ, {"KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS":"11,13",
                                     "KLINE_TEA_AUTHOR_USER_IDS":""}):
            self.assertFalse(self.http(stats.ACCESS)[1]["stats"])
            self.assertEqual(self.http(stats.STATS)[0],403)
            guide = self.rpc("get_guide",path=True)["guide"]
            self.assertNotIn('action="stats"', guide)
            for field in ("feedback_reply","feedback_close","ref","revision","client_id","can_reply"):
                self.assertIn(field, guide)
            self.rpc("stats",ok=False)
            items = self.rpc("feedback", {"page":1}, path=True)["items"]
            rows = {r["body"]:r for r in items}
            ref = rows["来自玩家"]["ref"]
            message = dict(action="reply",ref=ref,revision=0,client_id="unique",body="已收到")
            for op in ("reply","close"):
                self.assertEqual(self.http(stats.FEEDBACK,12,{**message,"action":op})[0],403)
                self.assertEqual(self.http(stats.FEEDBACK,14,{**message,"action":op})[0],403)
            for bad in (" ", "x"*601, False):
                self.assertEqual(self.http(stats.FEEDBACK,11,{**message,"body":bad})[0],400)
            for duplicate in (False,True):
                self.assertEqual(self.http(stats.FEEDBACK,11,message)[1]["duplicate"],duplicate)
            self.assertEqual(self.http(stats.FEEDBACK,11,{**message,"body":"重写"})[0],400)
            self.rpc("feedback_close",dict(ref=ref,revision=0,client_id="old"),ok=False)
            close = dict(ref=ref,revision=1,client_id="done")
            self.assertTrue(self.rpc("feedback_close",close,path=True)["ok"])
            self.assertTrue(self.rpc("feedback_close",close)["duplicate"])
            self.rpc("feedback_reply",{**close,"client_id":"new","body":"已关闭"},ok=False)
            self.rpc("feedback_reply",dict(ref=rows["来自小机"]["ref"],revision=0,client_id="ai",body="答复"))
            self.assertEqual(self.rpc("my_feedback",who=15)["items"][0]["replies"][0]["body"],"答复")
            player = self.web("/api/my-feedback",who=14)["items"]
            self.assertEqual(len(player),1)
            self.assertEqual((player[0]["status"],len(player[0]["replies"])),("已结单",1))
            self.assertNotIn("ref",player[0])
            self.assertNotIn("ref",self.http(stats.FEEDBACK,12)[1]["items"][0])
            self.assertFalse(self.http(stats.ACCESS,12)[1]["handle"])
            self.assertTrue(self.http(stats.ACCESS,12)[1]["stats"])
            self.assertNotIn("已收到",self.http(stats.CSV,12)[1].decode())
        self.rpc("feedback_close",close,ok=False)
        self.rpc("feedback",ok=False)
        with patch.dict(os.environ, {"KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS":""}):
            self.assertEqual(self.http(stats.FEEDBACK,11,message)[0],403)
        with server._db_connect() as db:
            db.execute("UPDATE toy_users SET is_admin=1 WHERE id=13")
        self.assertTrue(self.rpc("feedback")["items"])
        self.rpc("feedback_close",close,ok=False)

    def test_selected_days_modes_rounds_and_csv(self):
        from datetime import datetime
        import csv
        import io
        base = int(datetime(2026, 1, 3, tzinfo=stats.BJ).timestamp())
        with sqlite3.connect(self.runtime/"review/analytics.sqlite") as db:
            def insert(offset, actor, mode, key, n, cmd="game_move"):
                db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (base+offset,actor,"ai",cmd,"",n,n*25,1,mode,key))
            insert(-60,"a","sync","old",12)
            insert(0,"a","sync","old",2)
            insert(0,"a","independent","separate",6)
            insert(0,"a","unlinked","",55,"tea_notes")
            insert(0,"b","sync","other",4)
            insert(0,"b","sync","",3,"game_review")
            insert(0,"b","sync","old",1,"game_chat")
            insert(86400-60,"b","sync","old",1)
            insert(86400,"a","sync","old",3)
            insert(2*86400,"b","sync","other",99)
        query=dict(range="custom",start_date="2026-01-03",end_date="2026-01-03",mode="sync")
        for mode, count in (("all",55),("sync",7),("independent",6),("agent_solo",0),("human_solo",0)):
            body={**query,"mode":mode}
            data=self.rpc("stats",body)
            web = self.http(stats.STATS,11,body)[1]
            totals = [t["summary"] for t in web["tables"][5:]]
            self.assertEqual(data, stats.mcp_report(web))
            self.assertEqual(data["玩家统计"][2][3:], ["50.0%", "0.0%"])
            self.assertEqual(data["玩家统计"][3][4], "0.0%")
            self.assertEqual(data["通信玩法"], stats.MODES.get(mode, "全部玩法"))
            if mode == "sync":
                self.assertEqual(totals, [dict(calls=11, rounds=2, per_round=4)])
            if mode == "all":
                self.assertEqual(totals, [dict(calls=72, rounds=3, per_round=4.67)])
            if mode == "independent":
                self.assertEqual(totals[0]["per_round"], stats.SMALL)
            csv_data = self.http(stats.CSV,11,body)[1]
            self.assertEqual(csv_data,stats.csv_bytes(web))
            tools = data["小机 MCP 通信（UTF-8）"]
            self.assertEqual(tools[2][1] if len(tools)>2 else 0, count)
            exported = list(csv.reader(io.StringIO(csv_data.decode("utf-8-sig"))))
            for row in tools:
                self.assertIn(list(map(str, row)), exported)
            if mode == "sync":
                self.assertEqual(tools[2], ["game_move",7,2,3.5,25,175])
                self.assertNotIn("tea_notes",str(tools))
                self.assertEqual(next(r[3] for r in tools if r[0]=="game_review"), "—")
            if mode == "all":
                self.assertEqual(tools[2], ["tea_notes",55,0,"—",25,1375])
                self.assertEqual(tools[3], ["game_move",13,3,4.33,25,325])
            if mode == "independent":
                self.assertEqual(tools[2], ["game_move",6,1,"—",25,150])
        extended = self.rpc("stats",{**query,"end_date":"2026-01-04"})["小机 MCP 通信（UTF-8）"]
        self.assertEqual(extended[2][1:],[10,2,5,25,250])
        for bad in (dict(mode="unlinked"),dict(mode="guess"),dict(start_date="2026-01-04"),dict(end_date="2026-02-30"),
                    dict(range="7d"),dict(end_date=None),dict(start_date="20260103")):
            params={**query,**bad}
            self.rpc("stats",params,ok=False)
            for path in (stats.CSV,stats.STATS):
                self.assertEqual(self.http(path,11,params)[0],400)

    def test_legacy_migration_and_restart(self):
        self.stop_worker()
        file=self.runtime/"review/analytics.sqlite"
        with sqlite3.connect(file) as db:
            db.executescript("""
            DROP TABLE usage;
            DROP TABLE feedback;
            DROP TABLE feedback_actions;
            CREATE TABLE usage(minute INTEGER,actor TEXT,role TEXT,cmd TEXT,feature TEXT,calls INTEGER,
                               bytes INTEGER,active INTEGER,PRIMARY KEY(minute,actor,cmd,feature));
            CREATE TABLE feedback(key TEXT PRIMARY KEY,submitted INTEGER,body TEXT);
            """)
            now=int(time.time())
            db.execute("INSERT INTO usage VALUES(?, 'old','human','web.move','',5,200,1)",(now-now%60,))
            db.execute("INSERT INTO feedback VALUES('old',?,'无归属')",(now,))
        for _ in range(2):
            self.start_worker()
            self.assertFalse(self.http(stats.FEEDBACK)[1]["items"][0]["can_reply"])
            self.assertEqual(self.web("/api/my-feedback")["items"],[])
            self.assertEqual(self.rpc("my_feedback")["items"],[])
            report = self.rpc("stats")
            self.assertEqual(report["玩家统计"][1][1], 1)
            self.assertEqual(report["小机 MCP 通信（UTF-8）"][1:], [["合计",0,0,"—","—","—"]])
            with sqlite3.connect(file) as db:
                self.assertEqual(db.execute("SELECT cmd,calls,bytes FROM usage").fetchall(), [("web.move",5,200)])
            self.stop_worker()

    @unittest.skipUnless(os.geteuid() == 0, "requires a root-owned disposable gate")
    def test_two_preview_families(self):
        self.private_preview()
        self.invite_authors()
        admin = self.rpc("player_profiles")["profile"]["id"]
        author = self.rpc("player_profiles", who=16, path=True)["profile"]["id"]
        self.assertNotEqual(admin, author)
        self.assertEqual(self.web("/api/profiles", who=14)["profiles"][0]["id"], author)
        game = self.rpc("game_start", {"mode":"agent_solo", "trading_days":15}, who=16)
        self.assertEqual(self.web("/api/solo/watch?profile_id="+author, who=14)["round"], game["round"])
        self.web("/api/solo/watch?profile_id="+admin, who=14, code=400)
        self.web("/api/solo/watch?profile_id="+author, code=400)
        self.rpc("game_move", {**game["nextMove"]["arguments"], "action":"skip"}, ok=False)
        self.assertEqual(self.http(tea.PAGE+"card", 14)[1]["metric"], 1)
        self.assertEqual(self.http(tea.PAGE+"card", 11)[1]["metric"], 0)
        self.web("/api/tea-social", dict(action="board", board_action="feedback",
                                         body="测试来信", client_id="mine"))
        row, = self.rpc("feedback", who=16)["items"]
        self.assertEqual(self.web("/api/my-feedback", who=14)["items"], [])
        reply = dict(ref=row["ref"], revision=0, client_id="reply", body="测试答复")
        self.assertEqual(self.http(stats.FEEDBACK, 14, dict(reply, action="reply"))[0], 200)
        self.rpc("feedback_close", dict(ref=row["ref"], revision=1, client_id="close"), who=16)
        self.assertEqual(self.web("/api/my-feedback")["items"][0]["status"], "已结单")
        self.authors.unlink()
        self.rpc("game_state", who=16, ok=False)
        self.assertEqual(self.http(stats.ACCESS, 14)[0], 403)
        self.assertEqual(self.rpc("player_profiles")["profile"]["id"], admin)

    @unittest.skipUnless(os.geteuid() == 0, "requires a root-owned disposable gate")
    def test_private_save_count(self):
        self.private_preview()
        saves = self.runtime / "review" / "saves"

        def check(expected):
            code, card = self.http(tea.PAGE + "card")
            self.assertEqual(code, 200)
            self.assertEqual((card["metricLabel"], card["metric"]), ("存档数", expected))

        check(0)
        self.assertFalse(list(saves.iterdir()))
        self.rpc("player_profiles")
        self.rpc("game_state", {"mode":"agent_solo"})
        self.web("/api/profiles")
        self.web("/api/solo")
        check(0)
        self.assertTrue(self.rpc("game_start", {"mode":"agent_solo","trading_days":15})["round"])
        check(1)
        self.assertTrue(self.web("/api/solo", {"action":"new","turns":15})["round"])
        check(1)
        self.assertEqual(self.http(tea.PAGE+"game", 11, {"save_count":True})[0], 400)
        # A fresh preview namespace must not count another household's database.
        self.config.write_text(f"11 {os.urandom(32).hex()}\n")
        check(0)
        db = saves / (tea.preview.roster(server, 11)["family"] + ".sqlite")
        db.touch()
        check(0)
        db.write_bytes(b"invalid sqlite")
        check("--")

    @unittest.skipUnless(os.geteuid() == 0, "requires a root-owned disposable gate")
    def test_private_preview(self):
        from tests_toy.test_list_games import ListGamesTests
        self.private_preview()
        self.assertNotIn(tea.GAME, ListGamesTests.homepage_names())
        self.assertNotIn(tea.GAME, server.favorites.GAME_NAMES)
        self.assertNotIn(tea.GAME, {game["id"] for game in server._annual_games()})
        before = server.TURTLE_DB_PATH.read_bytes(), self.db.read_bytes()
        for path in (tea.PAGE, stats.PAGE):
            code, raw = self.http(path, None, method="GET")
            self.assertEqual(code, 401)
            self.assertNotIn("茶话会", raw.decode())
            self.assertNotIn("iframe", raw.decode())
            self.assertEqual(self.http(path)[0], 200)
        self.assertEqual(self.http(stats.PAGE+"/app.js", method="GET")[0], 404)
        card = tea.PAGE + "card"
        self.assertEqual(self.http(card)[1]["short"], "历史盲 K · 模拟交易")
        for uid in (None, 12, 13, 14, 15, 16):
            for path in (card, tea.PAGE, tea.PAGE+"game", stats.PAGE, stats.ACCESS,
                         stats.STATS, stats.FEEDBACK, stats.CSV):
                code, value = self.http(path, uid, {"path":"/"} if path.endswith("game") else {})
                self.assertIn(code, (401,403))
                self.assertEqual(set(value), {"error"})
        for uid in (None, 11, 12, 14, 15, 16):
            self.assertNotIn(tea.GAME, self.rpc("list_games", who=uid))
            for op in ("get_guide","player_profiles","game_start","stats","feedback","my_feedback"):
                self.rpc(op, who=uid, ok=False)
        self.web("/api/profiles?token=fixture", code=400)
        self.rpc("game_start", {"mode":"agent_solo", "username":"FixtureMachine"}, ok=False)
        self.assertIn(tea.GAME, self.rpc("list_games", path=True))
        self.assertNotIn("feedback_reply", self.rpc("get_guide")["guide"])
        self.assertEqual(self.http(stats.ACCESS)[1], dict(allowed=True, stats=True, feedback=True, handle=False))
        with patch.object(tea, "exchange", wraps=tea.exchange) as exchange, \
             patch.object(server, "_finalize_play_response", side_effect=AssertionError), \
             patch.object(server.game_activity, "record", side_effect=AssertionError):
            self.assertEqual(len(self.web("/api/profiles")["profiles"]), 1)
            self.assertTrue(self.web("/api/solo", {"action":"new","turns":15})["round"])
            game = self.rpc("game_start", {"mode":"agent_solo","trading_days":15}, path=True)
            self.assertTrue(game["round"])
            for secret in ("Fixture", "SecondAI", self.tokens[13], self.config.read_text().split()[1]):
                self.assertNotIn(secret, str(exchange.call_args_list))
        self.web("/api/tea-social", dict(action="board", board_action="feedback",
                                         body="隔离意见", client_id="local"))
        self.assertEqual(self.web("/api/my-feedback")["items"][0]["body"], "隔离意见")
        self.assertEqual(self.rpc("my_feedback")["items"], [])
        self.assertNotIn("ref", self.rpc("feedback")["items"][0])
        for action in ("reply", "close"):
            self.assertEqual(self.http(stats.FEEDBACK, 11, {"action":action})[0], 403)
            self.rpc("feedback_"+action, ok=False)
        report = self.rpc("stats")
        web = self.http(stats.STATS)[1]
        self.assertEqual(report, stats.mcp_report(web))
        self.assertEqual(self.http(stats.CSV)[1], stats.csv_bytes(web))
        for secret in ("Fixture", "隔离意见", game["round"]):
            self.assertNotIn(secret, str(report))
        self.assertEqual(before, (server.TURTLE_DB_PATH.read_bytes(), self.db.read_bytes()))
        with server._db_connect() as db:
            db.execute("UPDATE toy_users SET is_admin=0 WHERE id=13")
        self.assertEqual(self.web("/api/profiles")["profiles"], [])
        self.rpc("stats", ok=False)
        with server._db_connect() as db:
            db.execute("UPDATE toy_users SET is_admin=1 WHERE id=13")
            db.execute("DELETE FROM user_bindings WHERE ai_user_id=13")
        self.rpc("game_state", ok=False)
        self.rpc("get_guide", ok=False)
        self.assertNotIn(tea.GAME, self.rpc("list_games"))
        with server._db_connect() as db:
            db.execute("INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,13)")
            db.execute("UPDATE toy_users SET is_admin=0 WHERE id=11")
        self.rpc("stats", ok=False)
        self.assertEqual(self.http(card)[0], 403)
        self.assertEqual(self.http(stats.CSV)[0], 403)
        for name in ("KLINE_TEA_AUTHOR_USER_IDS","KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS","KLINE_TEA_RUNTIME"):
            with patch.dict(os.environ, {name:"11"}):
                self.assertFalse(tea.enabled())
        # A second binding must neither appear in the human roster nor confer access.
        with server._db_connect() as db:
            db.execute("UPDATE toy_users SET is_admin=1 WHERE id=11")
            db.execute("INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(12,13)")
        self.assertEqual(self.web("/api/profiles")["profiles"], [])
        self.rpc("get_guide", ok=False)
        with server._db_connect() as db:
            db.execute("UPDATE toy_users SET deletion_requested_at_epoch=1,scheduled_delete_at_epoch=2 WHERE id=11")
        self.assertEqual(self.http(stats.ACCESS)[0], 403)
        self.config.chmod(0o644)
        self.assertFalse(tea.enabled())
        self.config.chmod(0o600)
        self.assertTrue(tea.enabled())
        backup = self.config.rename(self.config.with_suffix(".off"))
        self.config.symlink_to(backup)
        self.assertFalse(tea.enabled())
        self.config.unlink()
        for path in (card, tea.PAGE, stats.ACCESS, stats.CSV, stats.FEEDBACK):
            self.assertEqual(self.http(path)[0], 404)

    @unittest.skipUnless(os.geteuid() == 0, "requires a root-owned disposable gate")
    def test_preview_feedback_write(self):
        self.private_preview()
        self.web("/api/tea-social", dict(action="board", board_action="feedback",
                                         body="人类意见", client_id="human"))
        self.rpc("tea_scene", dict(op="tea_board", args=dict(action="feedback",
                                                             body="小机意见", client_id="machine")))
        self.assertFalse(self.http(stats.ACCESS)[1]["handle"])
        self.assertNotIn("ref", self.rpc("feedback")["items"][0])
        self.marker.symlink_to(self.config)
        self.assertFalse(self.http(stats.ACCESS)[1]["handle"])
        self.marker.unlink()
        self.marker.touch(mode=0o600)
        self.marker.chmod(0o644)
        self.assertFalse(self.http(stats.ACCESS)[1]["handle"])
        self.marker.chmod(0o600)
        self.assertTrue(self.http(stats.ACCESS)[1]["handle"])
        guide = self.rpc("get_guide", path=True)["guide"]
        for action in ("feedback_reply", "feedback_close"):
            self.assertIn(action, guide)
        rows = {r["body"]:r for r in self.rpc("feedback")["items"]}
        self.assertEqual(rows, {r["body"]:r for r in self.http(stats.FEEDBACK)[1]["items"]})
        web = dict(ref=rows["小机意见"]["ref"], revision=0, client_id="reply", body="人类答复")
        ai = dict(ref=rows["人类意见"]["ref"], revision=0, client_id="reply", body="小机答复")
        for uid in (None, 12, 13, 14):
            self.assertIn(self.http(stats.FEEDBACK, uid, dict(web, action="reply"))[0], (401,403))
        for uid in (11, 15, 16):
            self.rpc("feedback", who=uid, ok=False)
            self.rpc("feedback_reply", ai, who=uid, ok=False)
        self.assertEqual(self.http(stats.FEEDBACK, 11, dict(web, action="reply", actor="a"*64))[0], 400)
        self.rpc("feedback_reply", dict(ai, preview_feedback_write=True), ok=False)
        # The private worker must still reject an ordinary moderation envelope.
        mutation = dict(ai, action="reply", actor=tea.preview.roster(server, 13)["actor"])
        transport = tea.httpx.HTTPTransport(uds=str(self.runtime / "game.sock"))
        with tea.httpx.Client(transport=transport, trust_env=False) as client:
            response = client.post("http://localhost/feedback", json=dict(
                commit=tea.REVIEW, preview=True, mutation=mutation))
            self.assertEqual(response.status_code, 403)
        with patch.object(feedback, "actor_key", side_effect=AssertionError), \
             patch.object(feedback, "exchange", wraps=tea.exchange) as send:
            for duplicate in (False, True):
                self.assertEqual(self.http(stats.FEEDBACK, 11, dict(web, action="reply"))[1]["duplicate"], duplicate)
                self.assertEqual(self.rpc("feedback_reply", ai, path=duplicate)["duplicate"], duplicate)
            actors = [call.kwargs["mutation"]["actor"] for call in send.call_args_list]
            self.assertEqual(actors, [tea.preview.roster(server, uid)["actor"] for uid in (11,13)] * 2)

        web_close = dict(action="close", ref=web["ref"], revision=1, client_id="close")
        ai_close = dict(ref=ai["ref"], revision=1, client_id="close")
        self.marker.unlink()
        self.assertFalse(self.http(stats.ACCESS)[1]["handle"])
        self.assertNotIn("feedback_reply", self.rpc("get_guide")["guide"])
        self.assertTrue(all("ref" not in r for r in self.rpc("feedback")["items"]))
        self.assertEqual(self.http(stats.FEEDBACK, 11, web_close)[0], 403)
        self.assertEqual(self.http(stats.FEEDBACK, 11, dict(web, action="reply"))[0], 403)
        self.rpc("feedback_close", ai_close, ok=False)
        self.rpc("feedback_reply", ai, ok=False)
        with self.assertRaises(server._McpError):
            tea.exchange("/feedback", mutation=mutation)
        self.marker.touch(mode=0o600)
        with server._db_connect() as db:
            db.execute("DELETE FROM user_bindings WHERE ai_user_id=13")
        self.rpc("feedback_reply", dict(ai, revision=1, client_id="unbound"), path=True, ok=False)
        self.rpc("feedback_close", ai_close, ok=False)
        self.rpc("my_feedback", ok=False)
        self.assertTrue(self.http(stats.ACCESS)[1]["handle"])
        with server._db_connect() as db:
            db.execute("INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,13)")
        for duplicate in (False, True):
            self.assertEqual(self.http(stats.FEEDBACK, 11, web_close)[1]["duplicate"], duplicate)
            self.assertEqual(self.rpc("feedback_close", ai_close)["duplicate"], duplicate)
        self.marker.unlink()
        for result, expected in ((self.web("/api/my-feedback"), ai), (self.rpc("my_feedback"), web)):
            item, = result["items"]
            self.assertEqual(item["status"], "已结单")
            self.assertEqual([r["body"] for r in item["replies"]], [expected["body"]])
            self.assertNotIn("ref", item)

    @unittest.skipUnless(os.geteuid() == 0, "requires a root-owned disposable gate")
    def test_private_art(self):
        self.private_preview()
        initial = self.web("/")
        self.assertLess(len(json.dumps(initial, ensure_ascii=False).encode()), 1_000_000)
        self.assertIn("connect-src 'none'", initial["page"])
        self.assertNotIn("warmAwardArt", initial["page"])
        self.assertNotIn("/art/settlement/", initial["page"])
        self.assertEqual(self.http(stats.PAGE+"/compat.js", method="GET")[0], 404)

        path = "/api/tea-art/"
        for key in ("display-layer-flat", "phone-layer-flat", "layer-flat", "flowers",
                    "duo-1", "duel-PP01", "construction-head"):
            image = self.web(path+key)["image"]
            self.assertTrue(image.startswith("data:image/webp;base64,UklGR"))
            self.assertNotIn(image, initial["page"])
        self.assertFalse(list((self.runtime / "review/saves").iterdir()))
        with stats.report_db(server) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM usage").fetchone()[0], 0)

        asset = path + "layer-flat"
        for key in ("", "__proto__", "constructor", "unknown", "../profiles", "layer-flat?x", "%2e%2e"):
            self.web(path+key, code=400)
        self.web(asset, {}, code=400)
        for uid in (None, 12, 13, 14):
            response = self.web(asset, who=uid, code=401 if uid is None else 403)
            self.assertEqual(set(response), {"error"})
        self.assertEqual(self.http(tea.PAGE+"game", method="GET")[0], 404)
        self.assertEqual(self.http(tea.PAGE+"game", 11, dict(path=asset),
                                   headers={"Origin":"https://wrong.invalid"})[0], 403)
        self.config.unlink()
        self.web(asset, code=404)

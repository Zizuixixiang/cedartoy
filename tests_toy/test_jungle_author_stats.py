"""Exercise the registered HTTP routes with real auth and only temporary storage."""
from contextlib import ExitStack
from email.message import Message
from http.client import parse_headers
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import game_activity
import jungle_author_stats as view
import server


class JungleAuthorStats(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.db = root / "sessions.db"
        self.saves = root / "saves"
        for key, value in {
            "TURTLE_DB_PATH": root / "accounts.db", "TOY_SECRET": "jungle-fixture-only",
            "SESSIONS_DB_PATH": self.db, "VENDOR_SAVE_ROOT": self.saves,
        }.items():
            self.stack.enter_context(patch.object(server, key, value))
        self.stack.enter_context(patch.dict(os.environ, {"JUNGLE_AUTHOR_USER_IDS": "11, 13"}))
        with server._db_connect() as conn:
            conn.executescript("""
                CREATE TABLE toy_users(id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT,
                  is_ai INTEGER, is_admin INTEGER DEFAULT 0, deleted_at TEXT, last_active_at TEXT);
                INSERT INTO toy_users(id,username,is_ai,is_admin) VALUES
                  (11,'FixtureAuthor',0,0),(12,'FixtureAdmin',0,1),(13,'FixtureMachine',1,0),(14,'FixturePlayer',0,0);
            """)
            server._init_account_security_schema(conn)
            self.tokens = {row["id"]: server._issue_initial_account_token_in_transaction(conn, dict(row))
                           for row in conn.execute("SELECT * FROM toy_users").fetchall()}
        self.db.touch()

    def call(self, path=view.STATS, who=11, body=None, *, method="POST", headers=None, raw=None):
        handler = object.__new__(server.CedarToyHandler)
        handler.command = method
        handler.request_version = "HTTP/1.1"
        handler.path = path
        handler.wfile = BytesIO()
        handler.log_request = lambda *args: None
        payload = json.dumps({} if body is None else body).encode() if raw is None else raw
        handler.rfile = BytesIO(payload)
        handler.headers = Message()
        request_headers = {
            "Host": "jungle.invalid", "Origin": "https://jungle.invalid",
            "Content-Type": "application/json", "Content-Length": str(len(payload)),
        }
        if who in self.tokens:
            request_headers["Authorization"] = "Bearer " + self.tokens[who]
        request_headers.update(headers or {})
        for name, value in request_headers.items():
            handler.headers[name] = value
        getattr(handler, "do_" + method)()
        wire = BytesIO(handler.wfile.getvalue())
        code = int(wire.readline().split()[1])
        response_headers = parse_headers(wire)
        self.assertEqual(response_headers.get_all("Cache-Control"), ["no-store"])
        if method == "POST":
            self.assertTrue(handler.close_connection)
            self.assertEqual(response_headers["Connection"], "close")
        data = wire.read()
        self.assertEqual(int(response_headers["Content-Length"]), len(data))
        if response_headers.get_content_type() == "application/json":
            return code, json.loads(data)
        return code, data

    def test_access_and_stats_use_live_human_grant_before_reading_data(self):
        with patch.object(view, "_activity") as events, patch.object(server, "_vendor_save_stats") as saves:
            self.assertEqual(self.call(view.ACCESS), (200, {"allowed": True}))
            for path in (view.ACCESS, view.STATS):
                self.assertEqual(self.call(path, who=None)[0], 401)
                self.assertEqual(self.call(path, who=None, headers={"Authorization": "Bearer invalid"})[0], 401)
                self.assertEqual(self.call(path, who=14, body={"user_id": 11})[0], 403)
                self.assertEqual(self.call(path, who=13)[0], 403)
                with patch.dict(os.environ, {"JUNGLE_AUTHOR_USER_IDS": "FixtureAuthor,０１１,0"}):
                    self.assertEqual(self.call(path)[0], 403)
            self.assertEqual(self.call(who=None, headers={"Cookie": "cedartoy_token=" + self.tokens[11]})[0], 401)
            with patch.dict(os.environ, {"JUNGLE_AUTHOR_USER_IDS": ""}):
                self.assertEqual(self.call()[0], 403)
            events.assert_not_called()
            saves.assert_not_called()

    def test_revocation_after_success_and_account_deletion(self):
        self.assertEqual(self.call()[0], 200)
        with patch.dict(os.environ, {"JUNGLE_AUTHOR_USER_IDS": ""}):
            self.assertEqual(self.call()[0], 403)
        with server._db_connect() as conn:
            conn.execute("UPDATE toy_users SET deleted_at=CURRENT_TIMESTAMP WHERE id=11")
        self.assertEqual(self.call()[0], 401)

    def test_live_roles_mcp_guides_and_independent_game_grants(self):
        def call(tool, args, who, via_path=False):
            token = self.tokens.get(who)
            with patch.object(server, "_auto_migrate_legacy_account_saves", side_effect=AssertionError), \
                 patch.object(server, "_finalize_play_response", side_effect=AssertionError), \
                 patch.object(server, "_feedback_unread_reminder", return_value=None), \
                 patch.object(server, "_mcp_forced_announcement", return_value=None), \
                 patch.object(server, "_duel_unread_request_reminder", return_value=None):
                reply = server._handle_root_mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": tool, "arguments": args}},
                    **({"path_token": token} if via_path else {"bearer_token": token}))
            return reply["result"]

        with patch.dict(os.environ, {"AUTOCHESS_AUTHOR_USER_IDS": "14"}):
            for who, jungle, chess in [(11, True, False), (12, True, True), (13, True, False),
                                       (14, False, True), (None, False, False)]:
                for game, allowed in [("jungle", jungle), ("autochess", chess)]:
                    guide = call("get_guide", {"game": game}, who)["content"][0]["text"]
                    self.assertEqual('action="stats"' in json.loads(guide)["guide"], allowed)
                args = {"game": "jungle", "action": "stats",
                        "params": {"range": "7d", "player_id": "11", "is_admin": True}}
                result = call("play", args, who, via_path=who == 13)
                self.assertEqual(result["isError"], not jungle, result)
                if jungle:
                    report = json.loads(result["content"][0]["text"])
                    self.assertEqual(report["lifecycle"]["new"], 0)
                    self.assertNotIn("slot", report)
            self.assertEqual(self.call(who=12)[0], 200)
            with server._db_connect() as conn:
                conn.execute("UPDATE toy_users SET is_admin=0 WHERE id=12")
            self.assertEqual(self.call(view.ACCESS, who=12)[0], 403)
            self.assertEqual(self.call(who=12)[0], 403)
            self.assertTrue(call("play", args, 12)["isError"])
            self.assertNotIn('action="stats"', json.loads(call("get_guide", {"game": "jungle"}, 12)
                                                        ["content"][0]["text"])["guide"])

    def test_all_window_edges_distinct_accounts_and_private_data(self):
        end = 1_800_000_000
        with sqlite3.connect(self.db) as conn:
            game_activity.init_db(conn)
            for duration in view.WINDOWS.values():
                conn.executemany("INSERT INTO game_activity_events VALUES (?,?,?,?,?)", [
                    (end - duration, "jungle", "private-id", "ai", "private-command"),
                    (end - duration - 0.1, "jungle", "private-id", "ai", "private-command"),
                ])
            conn.executemany("INSERT INTO game_activity_events VALUES (?,?,?,?,?)", [
                (end - 1, "jungle", "private-id", "human", "private-command"),
                (end, "jungle", "future", "ai", "private-command"),
                (end - 1, "other-game", "other-account", "ai", "private-command"),
            ])
        # Use the homepage provider against slot metadata; even unreadable JSON counts.
        for slot in ("11", "11:2", "guest:fixture"):
            path = self.saves / "jungle" / slot
            path.mkdir(parents=True)
            (path / "save.json").write_text("fixture-private-unparsed")
        other = self.saves / "jungle" / "unused"
        other.mkdir()
        (other / "save.corrupt").touch()
        with patch.object(view, "time", return_value=end):
            for index, period in enumerate(("1h", "24h", "7d", "14d", "30d")):
                with self.subTest(period=period):
                    code, data = self.call(body={"range": period})
                    self.assertEqual(code, 200)
                    self.assertEqual(data.pop("lifecycle")["new"], 0)
                    self.assertEqual(data, {
                        "range": period, "generated_at": "2027-01-15T08:00:00+00:00",
                        "ai_users": 1,
                        "operations": 2 + 2 * index, "current_saves": 3,
                    })

    def test_recorder_semantics_and_cross_game_isolation(self):
        ai = {"id": 71, "is_ai": True}
        for result, changed in (({"ok": True}, True), ({"duplicate": True}, True),
                                ({"error": "failure"}, True), ({"ok": True}, False)):
            game_activity.record(self.db, "jungle", "move", ai, result, changed=changed)
        game_activity.record(self.db, "other", "move", {"id": 72}, {"ok": True}, changed=True)
        game_activity.record(self.db, "jungle", "status", {"id": 73}, {"ok": True})
        code, data = self.call()
        self.assertEqual((code, data["ai_users"], data["operations"]), (200, 1, 1))
        self.assertEqual(self.call(body={"range": "7d", "game": "other"})[0], 400)

    def test_zero_missing_table_and_independent_failures(self):
        code, data = self.call()
        self.assertEqual((code, data["operations"], data["ai_users"], data["current_saves"]), (200, 0, 0, 0))
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT name FROM sqlite_master").fetchall(), [])
            game_activity.init_db(conn)
        with patch.object(server, "_vendor_save_stats", side_effect=PermissionError):
            code, data = self.call()
            self.assertEqual((code, data["operations"], data["current_saves"]), (200, 0, None))
        with sqlite3.connect(self.db) as conn:
            conn.execute("DROP TABLE game_activity_events")
            conn.execute("CREATE TABLE game_activity_events (broken)")
        self.assertEqual(self.call()[0], 503)
        self.db.unlink()
        self.assertEqual(self.call()[0], 503)
        self.assertFalse(self.db.exists())

    def test_routing_json_and_request_guards(self):
        for path in (view.PAGE, view.PAGE + "/app.js"):
            self.assertTrue(view.handles(path))
            self.assertEqual(self.call(path, who=None, method="GET")[0], 200)
        self.assertFalse(view.handles("/jungle/play"))
        self.assertEqual(self.call(view.STATS, method="GET")[0], 404)
        self.assertEqual(self.call(view.STATS + "?token=fixture", who=None)[0], 404)
        for body in ([], {"range": []}, {"range": "all"}, {"player_id": 11}):
            self.assertEqual(self.call(body=body)[0], 400)
        self.assertEqual(self.call(view.ACCESS, body={"username": "fixture"})[0], 400)
        self.assertEqual(self.call(raw=b'not-json')[0], 400)
        self.assertEqual(self.call(raw=b'{}', headers={"Content-Length": "10"})[0], 400)
        for headers, code in [
            ({"Origin": "https://different.invalid"}, 403), ({"Content-Type": "text/plain"}, 415),
            ({"Content-Length": "2000"}, 413), ({"Transfer-Encoding": "chunked"}, 400),
        ]:
            self.assertEqual(self.call(headers=headers)[0], code)

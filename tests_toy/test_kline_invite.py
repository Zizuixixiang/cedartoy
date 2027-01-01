"""Temporary accounts and real HTTP/MCP handlers. No author package or sockets."""
import json
import os
import sqlite3
import subprocess
import unittest
from unittest.mock import patch

from tests_toy.test_kline_tea import harness, server, stats, tea
from tests_toy import test_kline_tea as fixture


@unittest.skipUnless(os.geteuid() == 0, "requires root-owned disposable gates")
class Invite(unittest.TestCase):
    http = harness.JungleAuthorStats.call
    rpc = fixture.Integration.rpc
    web = fixture.Integration.web

    def setUp(self):
        harness.JungleAuthorStats.setUp(self)
        root = self.db.parent
        self.authors = root / "invite"
        self.marker = root / "write"
        gate = root / "gate"
        gate.write_text(f"11 {os.urandom(32).hex()}\n")
        gate.chmod(0o600)
        self.stack.enter_context(patch.multiple(tea.preview, CONFIG=gate, AUTHORS=self.authors,
                                                FEEDBACK_WRITE=self.marker, RUNTIME=root))
        self.stack.enter_context(patch.dict(os.environ, KLINE_TEA_MODE="preview", KLINE_TEA_RUNTIME="",
                                           KLINE_TEA_AUTHOR_USER_IDS="", KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS=""))
        for name in ("_mcp_forced_announcement", "_feedback_unread_reminder", "_auto_migrate_legacy_account_saves"):
            self.stack.enter_context(patch.object(server, name, return_value=None))
        with server._db_connect() as db:
            db.executescript("""
                ALTER TABLE toy_users ADD COLUMN deletion_requested_at_epoch INTEGER;
                ALTER TABLE toy_users ADD COLUMN scheduled_delete_at_epoch INTEGER;
                UPDATE toy_users SET is_admin=1 WHERE id IN (11,13);
                INSERT INTO toy_users(id,username,is_ai) VALUES(15,'InvitedAI',1),(16,'OtherAI',1);
                CREATE TABLE user_bindings(human_user_id, ai_user_id, created_at DEFAULT CURRENT_TIMESTAMP);
                INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,13),(14,15),(14,16);
            """)
            for row in db.execute("SELECT * FROM toy_users WHERE id>14").fetchall():
                self.tokens[row["id"]] = server._issue_initial_account_token_in_transaction(db, dict(row))
        self.original = [tea.preview.roster(server, i) for i in (11, 13)]
        self.authors.write_bytes(b"14 15\n")
        self.authors.chmod(0o600)

    def denied(self):
        self.assertEqual(self.http(stats.ACCESS, 14)[0], 403)
        self.assertFalse(server._can_view_game_stats(tea.GAME, 15))
        self.assertEqual(self.original, [tea.preview.roster(server, i) for i in (11, 13)])

    def test_invite_file_and_live_binding(self):
        for data in (b"14 15", b"14 15\r\n", b"14 15\n\n", b"14  15\n", b"014 15\n", b"14 0\n",
                     b"14 9223372036854775808\n", b"15 14\n", b"14 13\n", b"11 13\n", b"14 15\n12 16\n"):
            self.authors.write_bytes(data)
            self.denied()
        self.authors.write_bytes(b"14 15\n")
        for mode in (0o400, 0o640, 0o700, 0o4600):
            self.authors.chmod(mode)
            self.denied()
        self.authors.chmod(0o600)
        link = self.authors.with_suffix(".link")
        os.link(self.authors, link)
        self.denied()
        self.authors.unlink()
        self.authors.symlink_to(link)
        self.denied()
        link.replace(self.authors)
        for change, restore in (
            ("INSERT INTO user_bindings VALUES(12,15,'x')", "DELETE FROM user_bindings WHERE human_user_id=12"),
            ("UPDATE toy_users SET is_ai=0 WHERE id=15", "UPDATE toy_users SET is_ai=1 WHERE id=15"),
            ("UPDATE toy_users SET deleted_at='x' WHERE id=15", "UPDATE toy_users SET deleted_at=NULL"),
            ("UPDATE toy_users SET deletion_requested_at_epoch=1,scheduled_delete_at_epoch=2 WHERE id=14",
             "UPDATE toy_users SET deletion_requested_at_epoch=NULL,scheduled_delete_at_epoch=NULL"),
        ):
            with server._db_connect() as db:
                db.execute(change)
            self.denied()
            with server._db_connect() as db:
                db.execute(restore)
        self.assertTrue(self.http(stats.ACCESS, 14)[1]["handle"])
        with server._db_connect() as db:
            db.execute("DELETE FROM user_bindings WHERE ai_user_id=15")
        self.denied()
        for key in ("KLINE_TEA_AUTHOR_USER_IDS", "KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS"):
            with patch.dict(os.environ, {key: "14,15"}):
                self.assertFalse(tea.enabled())

    def test_invited_favorites(self):
        with server._db_connect() as db:
            server.favorites.init_schema(db)
        def request(uid, action="favorites"):
            return server._account_favorites(self.tokens[uid], dict(action=action, game=tea.GAME), human_only=uid==14)
        expected = [{"id":tea.GAME, "name":tea.TITLE}]
        self.assertEqual(request(14, "favorite_add")["self"]["games"], expected)
        self.assertEqual(request(15)["humans"][0]["games"], expected)
        self.assertNotIn(tea.GAME, str(request(16)))
        with self.assertRaises(server._McpError):
            request(16, "favorite_add")
        self.assertEqual(request(15, "favorite_add")["self"]["games"], expected)
        self.assertEqual(request(14, "favorite_remove")["self"]["games"], [])
        self.authors.unlink()
        self.assertNotIn(tea.GAME, str(request(15)))
        with self.assertRaises(server._McpError):
            request(14, "favorite_add")

    def test_routes_and_households(self):
        from tests_toy.test_list_games import ListGamesTests
        self.assertNotIn(tea.GAME, ListGamesTests.homepage_names())
        self.assertNotIn(tea.GAME, server._catalog_names())
        self.assertNotIn(tea.GAME, str(server._annual_games()))
        self.assertFalse(server._can_view_game_stats("wake", 14))
        human, machine = [tea.preview.roster(server, i) for i in (14, 15)]
        self.assertEqual(human["family"], machine["family"])
        self.assertNotEqual(human["family"], self.original[0]["family"])
        self.assertEqual(len({x["actor"] for x in [human, machine, *self.original]}), 4)
        member, = human["members"]
        self.assertEqual(machine["profile"], member["id"])
        self.assertNotIn("InvitedAI", str(machine))
        self.assertEqual(self.original, [tea.preview.roster(server, i) for i in (11, 13)])
        with self.assertRaises(server._McpError):
            tea.preview.roster(server, 15, allow_authors=False)
        for uid in (12, 16):
            self.assertNotIn(tea.GAME, self.rpc("list_games", who=uid))
            self.rpc("get_guide", who=uid, ok=False)
            self.rpc("game_start", who=uid, ok=False)
            self.assertEqual(self.http(tea.PAGE+"card", uid)[0], 403)
        self.assertEqual(self.http(stats.ACCESS, 15)[0], 403)
        self.rpc("stats", who=14, ok=False)
        for path in (tea.PAGE, stats.PAGE):
            self.assertEqual(self.http(path, 14)[0], 200)
            self.assertEqual(self.http(path, 14, method="GET")[0], 401)
        for via_path in (False, True):
            self.assertIn(tea.GAME, self.rpc("list_games", who=15, path=via_path))
            self.assertIn("feedback_reply", self.rpc("get_guide", who=15, path=via_path)["guide"])
        with patch.object(tea, "exchange") as send:
            send.return_value = {"save_count": 0}
            self.assertTrue(self.http(tea.PAGE+"card", 14)[1]["favoritable"])
            send.return_value = {"save_count": 2}
            self.assertEqual(self.http(tea.PAGE+"card", 14)[1]["metric"], "--")
            send.return_value = {"profiles": [member]}
            self.assertEqual(self.web("/api/profiles", who=14)["profiles"][0]["name"], "InvitedAI")
            self.assertEqual(send.call_args.kwargs["identity"], human)
            send.return_value = {"content": [{"type":"text","text":json.dumps({"profile":member})}]}
            self.assertEqual(self.rpc("player_profiles", who=15)["profile"]["name"], "InvitedAI")
            self.assertEqual(send.call_args.kwargs["identity"], machine)
            self.assertNotIn("InvitedAI", str(send.call_args_list))
            self.web("/api/solo", {"family":self.original[0]["family"]}, who=14, code=400)
            self.rpc("game_state", {"preview_feedback_write":True}, who=15, ok=False)
            send.side_effect = lambda *a, **kw: self.authors.unlink()
            self.web("/api/profiles", who=14, code=403)
        for uid in (None, 12, 14, 15, 16):
            self.assertNotIn(tea.GAME, self.rpc("list_games", who=uid))
            for op in ("get_guide", "player_profiles", "stats", "feedback", "feedback_close", "my_feedback"):
                self.rpc(op, who=uid, ok=False)
            for path in (tea.PAGE, tea.PAGE+"card", tea.PAGE+"game", stats.PAGE, stats.ACCESS,
                         stats.STATS, stats.CSV, stats.FEEDBACK):
                self.assertIn(self.http(path, uid)[0], (401, 403))

    @unittest.skipUnless(os.getenv("KLINE_TEST_NODE"), "requires Node 22 for the guestbook")
    def test_feedback_and_stats(self):
        directory = self.db.parent / "review"
        directory.mkdir()
        file = directory / "analytics.sqlite"

        def moderate(mutation):
            js = """import {metrics} from './kline_tea/metrics.mjs';
                    const book=metrics(process.argv[1]);
                    if(process.argv[2]) console.log(JSON.stringify(book.moderate(JSON.parse(process.argv[2]))));"""
            return subprocess.check_output([os.environ["KLINE_TEST_NODE"], "--input-type=module", "-e", js,
                                            str(file), json.dumps(mutation) if mutation else ""], text=True)

        def worker(request):
            payload = json.loads(request.content)
            self.assertEqual(request.url.path, "/feedback")
            self.assertEqual(set(payload), {"commit","preview","preview_feedback_write","mutation"})
            self.assertIs(payload["preview_feedback_write"], True)
            self.assertEqual(payload["mutation"]["actor"], tea.preview.roster(server, next(writers))["actor"])
            return tea.httpx.Response(200, json=json.loads(moderate(payload["mutation"])))

        writers = iter((14, 15))
        self.stack.enter_context(patch.object(tea.httpx, "HTTPTransport", return_value=tea.httpx.MockTransport(worker)))
        moderate(None)
        with sqlite3.connect(file) as db:
            db.execute("INSERT INTO feedback(key,submitted,body,owner,ref) VALUES('k',strftime('%s','now'),'匿名意见',?,?)",
                       (self.original[0]["actor"], "a"*32))
        self.assertEqual(self.rpc("stats", who=15), stats.mcp_report(self.http(stats.STATS, 14)[1]))
        self.assertNotIn("匿名意见".encode(), self.http(stats.CSV, 14)[1])
        self.assertEqual(self.rpc("my_feedback", who=15)["items"], [])
        self.assertEqual(self.web("/api/my-feedback", who=14)["items"], [])
        self.assertNotIn("ref", self.rpc("feedback")["items"][0])
        self.assertFalse(self.http(stats.ACCESS)[1]["handle"])
        self.marker.touch(mode=0o600)
        self.assertIn("feedback_close", self.rpc("get_guide")["guide"])
        self.marker.unlink()
        self.assertNotIn("feedback_close", self.rpc("get_guide")["guide"])
        row, = self.rpc("feedback", who=15)["items"]
        self.assertEqual(self.http(stats.FEEDBACK, 14)[1]["items"], [row])
        reply = dict(ref=row["ref"], revision=0, client_id="r", body="已收到", action="reply")
        self.assertEqual(self.http(stats.FEEDBACK, 11, reply)[0], 403)
        self.assertEqual(self.http(stats.FEEDBACK, 14, dict(reply, handle=True))[0], 400)
        self.assertEqual(self.http(stats.FEEDBACK, 14, reply)[1]["revision"], 1)
        close = dict(ref=row["ref"], revision=1, client_id="c")
        self.rpc("feedback_close", close, ok=False)
        self.assertTrue(self.rpc("feedback_close", close, who=15, path=True)["ok"])
        item, = self.web("/api/my-feedback")["items"]
        self.assertEqual((item["status"], item["replies"][0]["body"]), ("已结单", "已收到"))
        self.assertNotIn("ref", item)
        aggregate = stats.aggregate

        def revoke_during_read(*args, **kwargs):
            report = aggregate(*args, **kwargs)
            self.authors.unlink()
            return report

        with patch.object(stats, "aggregate", side_effect=revoke_during_read):
            self.assertEqual(self.http(stats.CSV, 14)[0], 403)
        self.marker.touch(mode=0o600)
        self.assertEqual(self.http(stats.FEEDBACK, 14, reply)[0], 403)
        self.rpc("feedback_close", close, who=15, ok=False)


class PublicCard(unittest.TestCase):
    http = harness.JungleAuthorStats.call

    def setUp(self):
        harness.JungleAuthorStats.setUp(self)
        with server._db_connect() as db:
            server.favorites.init_schema(db)
            db.executescript("""
                CREATE TABLE user_bindings(human_user_id, ai_user_id, created_at DEFAULT CURRENT_TIMESTAMP);
                INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,13);
            """)
        # Synthetic card only. The release, runtime and approval pin stay absent.
        self.stack.enter_context(patch.object(tea, "production", return_value=True))
        self.stack.enter_context(patch.object(tea, "enabled", return_value=True))
        self.stack.enter_context(patch.object(tea.preview, "selected", return_value=False))

    def test_favorites(self):
        from tests_toy.test_favorites import FavoritesTests

        def web(action="favorites"):
            method = "GET" if action == "favorites" else "POST"
            return FavoritesTests.http(self, "/api/auth/favorites", method=method, token=self.tokens[11],
                                       body=dict(action=action, game=tea.GAME))

        def mcp(action="favorites"):
            return json.loads(server._tool_list_games(path_token=self.tokens[13],
                                                      arguments=dict(action=action, game=tea.GAME)))

        games = [dict(id=tea.GAME, name="K线茶话会")]
        self.assertIn(games[0], server._annual_games())
        self.assertEqual(web("favorite_add")[0], 200)
        self.assertEqual(web()[1]["self"]["games"], games)
        self.assertEqual(mcp()["self"]["games"], [])
        self.assertEqual(mcp()["humans"][0]["games"], games)
        self.assertEqual(mcp("favorite_add")["self"]["games"], games)
        with patch.object(tea, "production", return_value=False):
            self.assertNotIn(tea.GAME, str(mcp()))
            self.assertNotIn(tea.GAME, str(web()))
            self.assertNotIn(tea.GAME, str(server._annual_games()))
            self.assertEqual(web("favorite_add")[0], 400)
            with self.assertRaises(server._McpError):
                mcp("favorite_remove")
        self.assertEqual(mcp()["self"]["games"], games)
        self.assertEqual(mcp("favorite_remove")["self"]["games"], [])
        self.assertEqual(web("favorite_remove")[1]["self"]["games"], [])
        self.assertNotIn(tea.GAME, str(mcp()))

    def test_read_only_card(self):
        path = tea.PAGE + "card"
        before = server.TURTLE_DB_PATH.read_bytes()
        with patch.object(tea, "exchange") as send:
            self.assertEqual(self.http(path, None)[0], 401)
            self.assertEqual(self.http(path, 13)[0], 403)
            self.assertEqual(self.http(path, 14, {"user_id":11})[0], 400)
            for uid, value, expected in ((11, 17, 17), (14, 17, 17), (11, 0, 0), (14, 1, 1),
                                         (11, -1, "--"), (11, True, "--"), (11, 2.5, "--"),
                                         (11, "2", "--"), (11, None, "--")):
                send.return_value = {"save_count": value, "internal": "private"}
                status, card = self.http(path, uid)
                self.assertEqual((status, card), (200, tea.card(expected)))
                self.assertTrue(card["favoritable"])
                self.assertNotIn("内部试玩", str(card))
                self.assertIn("西宁、徵远", str(card))
                self.assertEqual(send.call_args.kwargs["request"], {"save_count":True})
                self.assertEqual(send.call_args.kwargs["identity"], tea.identity(server, {"id":uid,"is_ai":0}))
            send.side_effect = tea._McpError(-32603, "offline")
            self.assertEqual(self.http(path, 11), (200, tea.card("--")))
        self.assertEqual(before, server.TURTLE_DB_PATH.read_bytes())

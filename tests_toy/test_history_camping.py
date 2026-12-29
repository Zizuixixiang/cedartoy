"""History aggregation with temporary accounts and a local Camping HTTP double."""
from contextlib import ExitStack, nullcontext
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from tests_toy.tarot_server_test_bootstrap import install_missing_optional_game_stubs

install_missing_optional_game_stubs()
import server


class HistoryCampingTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for name, value in (
            ("TURTLE_DB_PATH", root / "accounts.db"), ("SESSIONS_DB_PATH", root / "sessions.db"),
            ("CAMPING_PLAZA_DB_PATH", root / "camping.db"), ("TOY_SECRET", "history-fixture"),
        ):
            stack.enter_context(patch.object(server, name, value))
        server.CAMPING_PLAZA_DB_PATH.touch()
        stack.enter_context(patch.object(logging.getLogger("httpx"), "disabled", True))
        with server._db_connect() as db:
            db.executescript("""
                CREATE TABLE toy_users(id INTEGER PRIMARY KEY, username TEXT, is_ai INTEGER,
                    deleted_at TEXT, last_active_at TEXT);
                CREATE TABLE user_bindings(human_user_id INTEGER, ai_user_id INTEGER, created_at INTEGER);
                CREATE TABLE account_username_changes(id INTEGER PRIMARY KEY, user_id INTEGER, old_username TEXT);
                INSERT INTO toy_users VALUES (1,'本人',0,NULL,NULL),(2,'Bot2',1,NULL,NULL),
                    (3,'小机三',1,NULL,NULL),(4,'四',1,NULL,NULL),(5,'五',1,NULL,NULL),
                    (6,'六',1,NULL,NULL),(7,'Deleted',1,'gone',NULL),(8,'Other',1,NULL,NULL);
                INSERT INTO user_bindings VALUES (1,2,5),(1,3,6),(1,4,4),(1,5,3),(1,6,2),(1,7,7),(9,8,1);
                INSERT INTO account_username_changes(user_id,old_username) VALUES
                    (1,'Owner'),(2,'Old2'),(2,'Old2'),(2,'bad-name'),(3,'Old3'),(3,'New3'),(8,'Other8');
            """)
        self.token = server._create_account_jwt({"id": 1, "username": "本人", "is_ai": False})
        stack.enter_context(patch.object(server, "_auto_migrate_legacy_account_saves",
                                         side_effect=AssertionError("history must not migrate")))
        stack.enter_context(patch.object(server, "_public_user", lambda u: {"id": u["id"]}))
        stack.enter_context(patch.object(server, "_turtle_soup_stats", return_value={}))
        stack.enter_context(patch.object(server, "_duel_history_for_user", lambda u: {"owner": u["id"]}))
        stack.enter_context(patch.object(server, "DeeptalkStore")).return_value.history.return_value = {"rounds": []}
        for name, adapter in vars(server).items():
            if name.endswith("_adapter") and hasattr(adapter, "save_summary"):
                stack.enter_context(patch.object(adapter, "save_summary", lambda player: None))
        stack.enter_context(patch.object(server, "_garden_cat_save_summary", lambda player: None))
        stack.enter_context(patch.object(server, "_workkk_save_summary",
                                         lambda player: {"day": 9} if player == "4:3" else None))

        self.saves = {"1": {"day": 1}, "Owner": {"day": 99}, "3:5": {"day": 2},
                      "Old3": {"day": 3}, "New3": {"day": 4}, "6:2": {"day": 5}}
        self.players = []
        self.clients = []
        real_client = httpx.Client

        def client(**kwargs):
            instance = real_client(transport=httpx.MockTransport(self.respond), **kwargs)
            self.clients.append(instance)
            return instance

        stack.enter_context(patch.object(httpx, "Client", client))
        stack.enter_context(patch.object(httpx, "post", side_effect=AssertionError("unpooled request")))

    def respond(self, request):
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), server.CAMPING_PLAZA_BASE + "/internal/saves/summary")
        player = json.loads(request.content)["player_id"]
        self.players.append(player)
        if player in self.saves:
            return httpx.Response(200, json={"summary": self.saves[player]})
        return httpx.Response(404, json={"detail": "missing"})

    def test_matches_unpooled_history_and_reads_fresh_data_per_request(self):
        def unpooled(url, *, json, timeout):
            return self.respond(httpx.Request("POST", url, json=json))

        with (
            patch.object(server, "_history_camping_post", return_value=nullcontext(None)),
            patch.object(httpx, "post", unpooled),
        ):
            expected = server._account_web_history(self.token)
        aliases = {1: ["Owner"], 3: ["New3", "Old3"], 2: ["Bot2", "Old2"]}
        players = []
        for uid in (1, 3, 2, 4, 5, 6):
            players.extend([str(uid), *(f"{uid}:{s}" for s in range(2, 6)), *aliases.get(uid, [])])
        self.assertEqual(self.players, players)
        self.players.clear()
        actual = server._account_web_history(self.token)
        self.assertEqual(actual, expected)
        self.assertEqual(self.players, players)
        self.assertEqual(actual["self"]["saves"]["camping_plaza"]["slots"], [{"slot": 1, "day": 1}])
        self.assertEqual(actual["machines"][0]["saves"]["camping_plaza"]["slots"],
                         [{"slot": 1, "day": 4}, {"slot": 5, "day": 2}])
        self.assertEqual(len(self.clients), 1)
        self.assertTrue(self.clients[0].is_closed)
        self.saves.clear()
        again = server._account_web_history(self.token)
        self.assertEqual(self.players, players * 2)
        self.assertEqual(again["self"]["saves"], {})
        self.assertEqual(again["machines"][2]["saves"], {"workkk": {"slots": [{"slot": 3, "day": 9}]}})
        self.assertEqual(len(self.clients), 2)
        self.assertTrue(self.clients[1].is_closed)

    def test_no_client_without_auth_or_camping_database(self):
        with self.assertRaises(server._McpError) as error:
            server._account_web_history("")
        self.assertEqual(error.exception.code, -32001)
        server.CAMPING_PLAZA_DB_PATH.unlink()
        server._account_web_history(self.token)
        self.assertEqual(self.clients, [])

    def test_errors_abort_scan_and_close_client(self):
        for failure, code in ((httpx.ReadTimeout("slow"), -32603), (httpx.ConnectError("offline"), -32603),
                              (httpx.Response(503, json={"detail": "down"}), -32603),
                              (httpx.Response(422, json={"detail": "invalid"}), -32602)):
            with self.subTest(failure=failure), patch.object(self, "respond", side_effect=[
                httpx.Response(404), failure,
            ]) as post:
                with self.assertRaises(server._McpError) as error:
                    server._account_web_history(self.token)
                self.assertEqual(error.exception.code, code)
                self.assertEqual(post.call_count, 2)
                self.assertTrue(self.clients[-1].is_closed)

    def test_late_failure_returns_api_error_instead_of_partial_history(self):
        handler = object.__new__(server.CedarToyHandler)
        handler.headers = {"Authorization": "Bearer " + self.token}
        with (
            patch.object(self, "respond", side_effect=[
                httpx.Response(200, json={"summary": {"day": 1}}),
                httpx.Response(503, json={"detail": "unavailable"}),
            ]),
            patch.object(handler, "_send_json") as send,
        ):
            handler._handle_api_auth_history()
        send.assert_called_once_with({"error": "unavailable"}, status=400)
        self.assertTrue(self.clients[0].is_closed)

    def test_slow_empty_slots_share_budget_across_accounts(self):
        timeouts = []

        def slow(request):
            timeouts.append(request.extensions["timeout"]["read"])
            clock.monotonic.return_value += 0.5
            return httpx.Response(404)

        with patch.object(server, "time") as clock, patch.object(self, "respond", slow):
            clock.monotonic.return_value = 0
            with self.assertRaises(server._McpError) as error:
                server._account_web_history(self.token)
        self.assertEqual(error.exception.code, -32603)
        self.assertEqual(timeouts, [2.0] * 5 + [1.5, 1.0, 0.5])
        self.assertTrue(self.clients[0].is_closed)

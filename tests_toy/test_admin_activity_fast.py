import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import admin_dashboard
import game_activity
import server


class AdminActivityFastTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        paths = patch.multiple(server, TURTLE_DB_PATH=root / "accounts.db",
                               SESSIONS_DB_PATH=root / "sessions.db", DUEL_DB_PATH=root / "duel.db",
                               TOY_SECRET="activity-test")
        paths.start()
        self.addCleanup(paths.stop)
        with sqlite3.connect(server.TURTLE_DB_PATH) as conn:
            conn.executescript("""
                CREATE TABLE toy_users (id INTEGER PRIMARY KEY, is_admin INTEGER,
                                        deleted_at TEXT, last_active_at TEXT);
                INSERT INTO toy_users (id, is_admin) VALUES (1, 1), (2, 0);
            """)
        sqlite3.connect(server.DUEL_DB_PATH).close()
        self.admin = server._create_account_jwt({"id": 1, "username": "Admin"})
        self.reader = server._create_account_jwt({"id": 2, "username": "Reader"})
        saves = patch.object(server, "_public_game_stats", return_value={"duel": {"save_count": 7}})
        self.saves = saves.start()
        self.addCleanup(saves.stop)

    def get(self, query, token):
        handler = object.__new__(server.CedarToyHandler)
        handler.path = "/api/admin/activity" + query
        handler.headers = {"Authorization": f"Bearer {token}"} if token else {}
        handler._send_json = Mock()
        handler.do_GET()
        handler._send_json.assert_called_once()
        args, kwargs = handler._send_json.call_args
        self.assertEqual(kwargs["extra_headers"]["Cache-Control"], "no-cache, no-store")
        return kwargs.get("status", 200), args[0]

    def test_legacy_and_panel_overview(self):
        with sqlite3.connect(server.SESSIONS_DB_PATH) as conn:
            game_activity.init_db(conn)
            conn.execute("INSERT INTO game_activity_events VALUES (?, 'duel', '1', 'human', 'play')",
                         (time.time() - 30,))
        with patch.object(admin_dashboard, "_collect_duel", return_value={"ok": True}), \
             patch.object(admin_dashboard, "_collect_turtle", return_value={"ok": True}), \
             patch.object(server, "_activity_catalog", return_value=[{"game": "duel", "name": "双弈"}]):
            status, legacy = self.get("", self.admin)
            self.assertEqual(status, 200)
            self.assertEqual(legacy["range"]["key"], "1h")
            game, = legacy["overview"]["games"]
            self.assertEqual(game["save_count"], 7)
            self.assertEqual(game["active_users"], 1)
            self.saves.assert_called_once_with(strict=True)
            self.saves.reset_mock()
            for key in admin_dashboard.RANGE_LABELS:
                with self.subTest(key=key):
                    status, panel = self.get(f"?range={key}&view=panel", self.admin)
                    self.assertEqual(status, 200)
                    self.assertEqual(panel.keys(), legacy.keys())
                    self.assertEqual(panel["range"]["key"], key)
                    self.assertEqual(panel["overview"], {"ok": True, "games": [dict(game, save_count=None)]})
            self.assertEqual(self.get("?range=invalid&view=panel", self.admin)[0], 400)
            self.assertEqual(self.get("?view=unknown", self.admin)[0], 400)
            self.saves.assert_not_called()

    def test_lifetime_only(self):
        counts = {"total": 6, "playing": 3, "finished": 2, "archived": 1}
        with patch.object(server, "build_activity_dashboard") as dashboard, \
             patch.object(admin_dashboard, "_duel_lifetime", return_value=counts) as lifetime:
            status, data = self.get("?view=duel_lifetime", self.admin)
            self.assertEqual(status, 200)
            self.assertEqual(set(data), {"generated_at", "lifetime"})
            time.strptime(data["generated_at"], "%Y-%m-%dT%H:%M:%SZ")
            self.assertEqual(data["lifetime"], counts)
            lifetime.assert_called_once_with(server.DUEL_DB_PATH)
            dashboard.assert_not_called()
            self.saves.assert_not_called()

    def test_lifetime_unavailable(self):
        unavailable = (503, {"error": "双弈累计数据暂时不可用"})
        with patch.object(server, "build_activity_dashboard") as dashboard:
            self.assertEqual(self.get("?view=duel_lifetime", self.admin), unavailable)
            with patch.object(admin_dashboard, "_duel_lifetime", side_effect=ValueError("private detail")), \
                 self.assertLogs(server.logger, level="ERROR"):
                self.assertEqual(self.get("?view=duel_lifetime", self.admin), unavailable)
            dashboard.assert_not_called()
            self.saves.assert_not_called()

    def test_auth_before_metrics(self):
        with patch.object(server, "build_activity_dashboard") as dashboard, \
             patch.object(admin_dashboard, "_duel_lifetime") as lifetime:
            for query in ("", "?view=panel", "?view=duel_lifetime"):
                with self.subTest(query=query):
                    self.assertEqual(self.get(query, None)[0], 401)
                    self.assertEqual(self.get(query, self.reader)[0], 403)
            dashboard.assert_not_called()
            lifetime.assert_not_called()
            self.saves.assert_not_called()

import csv
import io
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime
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
                               STATISTICS_DB_PATH=root / "statistics.db",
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
            for query in ("", "?view=panel", "?view=duel_lifetime", "?view=statistics",
                          "?view=statistics&format=csv", "?view=room_metrics&game=duel"):
                with self.subTest(query=query):
                    self.assertEqual(self.get(query, None)[0], 401)
                    self.assertEqual(self.get(query, self.reader)[0], 403)
            dashboard.assert_not_called()
            lifetime.assert_not_called()
            self.saves.assert_not_called()

    def test_statistics_calendar_days_and_validation(self):
        from cedar_backend.operations_dashboard import report_window
        clock = datetime(2026, 12, 1, 0, 1, 23, tzinfo=admin_dashboard.SHANGHAI)
        def stamp(day):
            return int(datetime.fromisoformat(day).replace(tzinfo=admin_dashboard.SHANGHAI).timestamp())
        for key, first in (("month", "2026-12-01"), ("7d", "2026-11-25"), ("30d", "2026-11-02")):
            with self.subTest(key=key):
                start, end, label = report_window({"range": [key]}, clock)
                self.assertEqual((start, end), (stamp(first), stamp("2026-12-01T00:01:00")))
        self.assertEqual(report_window({"range": ["all"]}, clock)[0], 0)
        params = {"range": ["custom"], "start": ["2026-09-27"], "end": ["2026-09-28"]}
        self.assertEqual(report_window(params, clock)[:2], (stamp("2026-09-27"), stamp("2026-09-29")))
        for end in ("2026-09-26", "2026-12-02", "2026-02-30", "20261201"):
            with self.assertRaises(ValueError):
                report_window(dict(params, end=[end]), clock)

    def test_statistics_result_and_export_privacy(self):
        source = {"rows": [{"label": " =2+2", "value": None, "detail": "多行,口径\n第二行"}],
                  "trend": [{"date": "2026-12-01", "human": 1, "ai": None, "operations": 9}],
                  "games": [{"game": "eco", "human": 1, "ai": 0, "operations": 9}], "coverage": "测试"}
        with patch("cedar_backend.operations_statistics.report", return_value=source) as read, \
             patch.object(server, "_activity_catalog", return_value=[{"game": "eco", "name": "@测试"}]), \
             patch.object(server, "build_activity_dashboard") as legacy:
            status, report = self.get("?view=statistics&section=games&range=all&grain=month", self.admin)
            self.assertEqual(status, 200)
            self.assertEqual(report["catalog"], {"eco": "@测试"})
            self.assertEqual(read.call_args.args[:3], (server.STATISTICS_DB_PATH, "games", 0))
            self.assertIsNone(read.call_args.kwargs["game"])
            self.assertEqual(read.call_args.kwargs["granularity"], "month")
            for query in ("&section=error", "&section=overview&game=eco", "&range=999d", "&grain=q",
                          "&format=jsonp", "&range=custom"):
                self.assertEqual(self.get("?view=statistics" + query, self.admin)[0], 400)

            handler = object.__new__(server.CedarToyHandler)
            handler.path = "/api/admin/activity?view=statistics&section=games&format=csv"
            handler.headers = {"Authorization": f"Bearer {self.admin}"}
            handler.wfile = io.BytesIO()
            handler.send_response = Mock()
            handler.send_header = Mock()
            handler.end_headers = Mock()
            handler.do_GET()
            handler.send_response.assert_called_once_with(200)
            handler.send_header.assert_any_call("Cache-Control", "no-cache, no-store")
            rows = list(csv.reader(io.StringIO(handler.wfile.getvalue().decode("utf-8-sig"))))
            self.assertIn(["游戏统计", "", "' =2+2", "暂无数据", "多行,口径\n第二行"], rows)
            self.assertIn(["游戏", "'@测试", "活跃人类", "1", ""], rows)
            legacy.assert_not_called()
            self.saves.assert_not_called()

    def test_room_stats_isolated_by_game_and_legacy_range(self):
        with patch.object(admin_dashboard, "_collect_duel", return_value={"ok": True}) as duel, \
             patch.object(admin_dashboard, "_collect_turtle", return_value={"ok": True}) as turtle:
            self.assertEqual(self.get("?view=room_metrics&game=duel&range=10m", self.admin)[0], 200)
            duel.assert_called_once()
            turtle.assert_not_called()
            self.assertEqual(self.get("?view=room_metrics&game=turtle_soup&range=24h", self.admin)[0], 200)
            turtle.assert_called_once()
            self.assertEqual(self.get("?view=room_metrics&game=duel&range=all", self.admin)[0], 400)
            self.assertEqual(self.get("?view=room_metrics&game=eco&range=1h", self.admin)[0], 400)
            self.saves.assert_not_called()

    def test_missing_statistics_degrades_without_initializing(self):
        with self.assertLogs(server.logger, level="WARNING"):
            self.assertEqual(self.get("?view=statistics", self.admin), (503, {"error": "运营汇总暂不可用"}))
        self.assertFalse(server.STATISTICS_DB_PATH.exists())
        with patch("cedar_backend.operations_statistics.report", side_effect=ValueError("private detail")), \
             self.assertLogs(server.logger, level="WARNING"):
            self.assertEqual(self.get("?view=statistics&format=csv", self.admin), (503, {"error": "运营汇总暂不可用"}))

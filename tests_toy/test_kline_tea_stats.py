"""Aggregate regression tests. No worker, accounts or game saves required."""
import csv
from datetime import datetime
import io
import sqlite3
import unittest
from unittest.mock import patch

from kline_tea import stats


DAY = 86400
TODAY = int(datetime(2026, 1, 4, tzinfo=stats.BJ).timestamp())
NOW = TODAY + 36000


class TeaStats(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE usage(minute INTEGER, actor, role, cmd, feature, calls, bytes, active, mode, round_key);
            CREATE TABLE rounds(key, owner, mode, turns, started, advanced, days, done);
        """)

    def visit(self, days, actor, role="human", *, cmd=None, mode="sync", key="",
              count=1, size=20, active=1, seconds=0):
        if cmd is None:
            cmd = "web.move" if role == "human" else "game_move"
        self.db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (TODAY - days * DAY + seconds, actor, role, cmd, "", count, size, active, mode, key))

    def report(self, **params):
        with patch.object(stats, "report_db", return_value=self.db), patch.object(stats.time, "time", return_value=NOW):
            return stats.read(None, params)

    def test_calendar_boundaries_rolling_hours_and_first_ever(self):
        for days in (7, 14, 30):
            with self.subTest(days=days):
                self.db.execute("DELETE FROM usage")
                self.visit(days, "old", seconds=DAY-60)
                self.visit(days, "outside", seconds=DAY-60)
                self.visit(days-1, "old")
                self.visit(days-1, "new", "ai")
                self.visit(1, "new", "ai")
                self.visit(0, "today")
                self.visit(0, "ignored", active=0)
                report = self.report(range=f"{days}d")
                rows = report["tables"][0]["rows"]
                self.assertEqual(len(rows), days)
                self.assertEqual([rows[-1][0], rows[0][0]], [report["start_date"], "2026-01-04"])
                summary = report["summary"]
                self.assertEqual((summary["active"], summary["first"]), (3, 2))
                self.assertEqual(summary["human"], dict(active=2, first=1))
                self.assertEqual(summary["ai"], dict(active=1, first=1))
                self.assertEqual(report["communication"]["calls"], 2)
                custom = self.report(start_date=report["start_date"], end_date=report["end_date"])
                self.assertEqual(custom["summary"], summary)
                self.assertEqual(custom["tables"], report["tables"])
        for hours in (1, 24):
            self.db.execute("DELETE FROM usage")
            start = NOW - hours*3600
            self.visit(0, "before", "ai", seconds=start-TODAY-60)
            self.visit(0, "start", "ai", seconds=start-TODAY)
            self.visit(0, "now", "ai", seconds=NOW-TODAY)
            self.visit(0, "later", "ai", seconds=NOW-TODAY+60)
            report = self.report(range=f"{hours}h")
            self.assertEqual(report["summary"]["active"], 2)
            self.assertEqual(report["communication"]["calls"], 2)

    def test_return_pairs_are_deduplicated_and_require_complete_days(self):
        for days in (15, 14, 13, 8, 7):
            self.visit(days, "repeat")
        for days in (15, 10, 9):
            self.visit(days, "later", "ai")
        self.visit(8, "absent")
        self.visit(7, "not-ready")
        self.visit(1, "yesterday")
        self.visit(0, "yesterday")
        self.visit(0, "not-ready")
        s = self.report(range="30d")["summary"]
        self.assertEqual(s["next_day"], dict(eligible=4, returned=2, rate="50.0%"))
        self.assertEqual(s["day7"], dict(eligible=3, returned=1, rate="33.3%"))
        self.assertEqual(self.report(range="7d")["summary"]["day7"],
                         dict(eligible=0, returned=None, rate=None))
        # The last day of a historical selection is complete. No look-ahead beyond it.
        s = self.report(start_date="2025-12-20", end_date="2025-12-21")["summary"]
        self.assertEqual(s["next_day"], dict(eligible=2, returned=1, rate="50.0%"))
        self.assertIsNone(s["day7"]["rate"])

    def test_mature_zero_is_distinct_from_unobserved(self):
        for actor in ("a", "b"):
            self.visit(8, actor)
        s = self.report(range="14d")["summary"]
        self.assertEqual(s["day7"], dict(eligible=2, returned=0, rate="0.0%"))
        self.assertEqual(s["next_day"], s["day7"])
        self.assertIn("7日,2,0,0.0%", stats.csv_bytes(self.report(range="14d")).decode())

    def test_completed_rounds_and_single_account_mask(self):
        self.visit(4, "only")
        self.visit(3, "only")
        for i, (days, done) in enumerate([(7, 1), (6, 1), (1, 1), (1, 0)]):
            t = TODAY-days*DAY
            self.db.execute("INSERT INTO rounds VALUES(?,?,?,?,?,?,?,?)",
                            (i, "only", "sync" if i < 2 else "independent", 15, t, t, 5, done))
        s = self.report()["summary"]
        self.assertEqual((s["started"], s["done"], s["completion"]), (3, 2, "66.7%"))
        self.assertEqual(s["next_day"], dict(eligible=1, returned=None, rate=None))

    def test_calls_distinct_rounds_browsing_weighted_bytes_and_export(self):
        self.visit(3, "a", "ai", key="r1", count=2, size=80)
        self.visit(1, "b", "ai", key="r1", count=3, size=120)
        self.visit(0, "b", "ai", key="r2", count=5, size=100)
        self.visit(0, "a", "ai", cmd="game_chat", key="r2", count=2)
        self.visit(0, "b", "ai", cmd="game_review", count=6)
        self.visit(0, "h", cmd="web.gallery", mode="human_solo", count=4)
        self.visit(0, "a", "ai", cmd="player_profiles", mode="unlinked", count=9, active=0)
        all_modes = self.report()
        self.assertEqual(all_modes["communication"],
                         dict(calls=27, addressed=12, rounds=2, per_round=6))
        selected = self.report(mode="sync")
        self.assertEqual(selected["summary"], all_modes["summary"])
        self.assertEqual(selected["communication"]["calls"], 18)
        self.assertEqual(selected["tables"][5]["rows"][0], ["game_move", 10, 30, 300, 5])
        self.assertEqual(selected["tables"][5]["rows"][-1][2:], [stats.SMALL]*3)
        self.assertEqual(self.report(mode="human_solo")["communication"],
                         dict(calls=0, addressed=0, rounds=0, per_round=None))
        with self.assertRaises(ValueError):
            self.report(mode="unlinked")
        web = stats.aggregate(self.db, "7d", NOW, web=True)
        self.assertEqual(web["summary"], all_modes["summary"])
        self.assertEqual(web["communication"], all_modes["communication"])
        self.assertEqual(stats.csv_bytes(web), stats.csv_bytes(all_modes))
        rows = list(csv.reader(io.StringIO(stats.csv_bytes(web).decode("utf-8-sig"))))
        self.assertIn(["合计", "3", "3"], rows)
        self.assertIn(["27", "12", "2", "6.0"], rows)
        self.assertIn(["game_move", "10", "30.0", "300", "5.0"], rows)
        selected_csv = stats.csv_bytes(selected).decode()
        self.assertNotIn("player_profiles", selected_csv)
        self.assertNotIn("web.", selected_csv)
        self.assertIn("18,12,2,6.0", selected_csv)

    def test_one_tool_across_modes_and_roundless_calls(self):
        self.visit(0, "a", "ai", cmd="game_review", key="r1", count=3, size=60)
        self.visit(0, "b", "ai", cmd="game_review", mode="independent", key="r2", count=5, size=140)
        self.visit(0, "a", "ai", cmd="game_review", mode="sync", count=1, size=10)
        self.visit(0, "b", "ai", cmd="game_review", mode="unlinked", count=1, size=20)
        self.visit(0, "h", cmd="web.review", key="r3", count=19, size=900)
        combined = self.report()
        self.assertEqual(combined["communication"], dict(calls=10, addressed=8, rounds=2, per_round=4))
        self.assertEqual(combined["tables"][5]["rows"], [["game_review",10,23,230,4]])
        sync = self.report(mode="sync")
        self.assertEqual(sync["communication"], dict(calls=4, addressed=3, rounds=1, per_round=stats.SMALL))
        self.assertEqual(sync["tables"][5]["rows"], [["game_review",4,stats.SMALL,stats.SMALL,stats.SMALL]])

    def test_old_calls_keep_their_source_without_borrowing_a_mode(self):
        self.visit(0, "a", "ai", cmd="web.move", mode="unlinked", count=12)
        self.visit(0, "a", "ai", cmd="web.move", mode="sync", key="real", count=2)
        self.visit(0, "b", "ai", cmd="game_move", mode="unknown", count=7)
        calls = self.report()["communication"]
        self.assertEqual(calls, dict(calls=7, addressed=0, rounds=0, per_round=None))
        self.assertEqual(self.report(mode="sync")["communication"]["calls"], 0)
        self.assertEqual(self.report(mode="independent")["communication"]["calls"], 0)

    def test_legacy_web_only_and_mixed_mcp(self):
        self.visit(0, "h", cmd="web.tea-social", mode="unlinked", count=15)
        self.visit(0, "h", cmd="web.feedback", mode="unlinked", count=3)
        self.visit(0, "h", cmd="web.profiles", count=1)
        web_only = self.report()
        self.assertEqual(web_only["summary"]["active"], 0)
        self.assertEqual(web_only["communication"]["calls"], 0)
        self.assertEqual(web_only["tables"][5]["rows"], [])
        for cmd in ("player_profiles", "tea_board.feedback"):
            self.visit(0, "a", "ai", cmd=cmd, count=3, mode="unlinked", active=0)
        mixed = self.report()
        self.assertEqual(mixed["communication"], dict(calls=6, addressed=0, rounds=0, per_round=None))
        self.assertEqual(mixed["summary"]["active"], 0)
        self.assertEqual(mixed["tables"][5]["rows"], [
            [cmd, 3, stats.SMALL, stats.SMALL, None] for cmd in ("player_profiles", "tea_board.feedback")])
        self.assertEqual(len(mixed["tables"]), 6)
        exported = stats.csv_bytes(mixed).decode()
        self.assertIn("6,0,0,—", exported)
        for label in ("web.", "网页请求", "未关联", "公共及其他操作", "unlinked"):
            self.assertNotIn(label, str(mixed) + exported)
        for mode in stats.MODES:
            self.assertEqual(self.report(mode=mode)["communication"]["calls"], 0)
        self.assertEqual(self.db.execute("SELECT sum(calls) FROM usage").fetchone()[0], 25)

    def test_web_signals_and_legacy_history_share_one_cohort(self):
        self.visit(3, "h", cmd="web.tea-social")
        self.visit(2, "prior")
        self.db.execute("CREATE TABLE web_activity(day,actor,feature,first_minute,last_minute)")
        self.db.executemany("INSERT INTO web_activity VALUES(?,?,?,?,?)", [
            (0, "h", "notes", TODAY, NOW), (0, "prior", "notes", NOW, NOW),
            (0, "h", "review", NOW, NOW)])
        today = self.report(start_date="2026-01-04", end_date="2026-01-04")
        self.assertEqual(today["summary"]["human"], dict(active=2, first=1))
        self.assertEqual(today["tables"][4]["rows"][2], ["个人笔记", 2, "100.0%"])
        hour = self.report(range="1h")
        self.assertEqual(hour["summary"]["human"], dict(active=2, first=0))
        self.assertEqual(hour["tables"][4]["rows"][2], ["个人笔记", 2, "100.0%"])
        self.assertEqual(hour["communication"]["calls"], 0)

    def test_empty_and_inclusive_custom_dates(self):
        self.visit(2, "before", seconds=DAY-60)
        self.visit(1, "start")
        self.visit(1, "end", seconds=DAY-60)
        self.visit(0, "after")
        s = self.report(start_date="2026-01-03", end_date="2026-01-03")["summary"]
        self.assertEqual(s["active"], 2)
        empty = self.report(start_date="2020-01-01", end_date="2020-01-31")
        self.assertEqual(empty["summary"]["active"], 0)
        self.assertIsNone(empty["summary"]["completion"])
        self.assertIsNone(empty["summary"]["next_day"]["rate"])
        self.assertEqual(empty["communication"]["calls"], 0)
        self.assertIsNone(empty["communication"]["per_round"])

import io
from contextlib import closing, redirect_stdout
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from cedar_backend import operations_statistics as stats
from scripts import operations_statistics as cli


def source(path, events):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            """CREATE TABLE game_activity_events (
            occurred_at REAL,game TEXT,identity_type TEXT,identity_id TEXT)"""
        )
        db.executemany("INSERT INTO game_activity_events VALUES (?,?,?,?)", events)


class ActivityStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.seed = self.root / "seed.db"
        self.key = self.root / "dedup.key"
        self.start = cli.from_bj("2026-09-30 00:00:00")
        self.cut = self.start + stats.DAY
        self.end = self.start + stats.DAY * 9
        self.args = SimpleNamespace(
            archive_db=self.root / "old.db",
            live_db=self.root / "recent.db",
            archive_name="archive-A",
            until="2026-10-09",
            cutover="2026-10-01",
            key_file=self.key,
            db=self.seed,
        )
        self.events = [
            (self.start, "eco", "human", "private-A"),
            (self.start + 3, "eco", "human", "private-A"),
            (self.start + 10, "duel", "human", "private-A"),
            (self.start + 65, "eco", "ai", "private-A"),
            (self.cut, "duel", "human", "private-A"),
            (self.cut + 60, "duel", "ai", "private-B"),
            (self.start + 7 * stats.DAY + 600, "eco", "human", "private-A"),
            (self.end, "duel", "ai", "excluded-end"),
        ]
        source(self.args.archive_db, self.events[:6] + [(self.start + 15, "duel", "system", "npc")])
        source(self.args.live_db, self.events[2:])
        with redirect_stdout(io.StringIO()):
            cli.seed(self.args)

    def test_seed_range_role_game_retention_and_raw_cleanup(self):
        with redirect_stdout(io.StringIO()):
            cli.seed(self.args)
        self.args.archive_db.unlink()
        self.args.live_db.unlink()
        with closing(stats.read_only(self.seed)) as db:
            self.assertEqual(db.execute("SELECT ops,humans,ais FROM seed_verified").fetchone(), (7, 1, 2))
            self.assertEqual(
                db.execute(
                    "SELECT day,lag,returned,eligible FROM activity_retention WHERE day=? ORDER BY lag",
                    (self.start,),
                ).fetchall(),
                [(self.start, 1, 1, 2), (self.start, 7, 1, 2)],
            )
            self.assertEqual(
                db.execute(
                    "SELECT human_returned,human_eligible FROM activity_retention WHERE day=? AND lag=7",
                    (self.start,),
                ).fetchone(),
                (1, 1),
            )
        data = stats.report(self.seed, "overview", 0, self.end, granularity="month")
        self.assertEqual(
            [(x["date"], x["human"], x["ai"], x["operations"]) for x in data["trend"]],
            [("2026-09", 1, 1, 4), ("2026-10", 1, 1, 3)],
        )
        self.assertEqual(next(r["value"] for r in data["rows"] if r.get("key") == "active"), 3)
        games = stats.report(self.seed, "games", self.start, self.end)["games"]
        self.assertEqual(
            games,
            [dict(game="eco", human=1, ai=1, operations=4), dict(game="duel", human=1, ai=1, operations=3)],
        )
        missing = stats.report(self.seed, "overview", self.end + 60, self.end + 3600)
        self.assertIsNone(next(r["value"] for r in missing["rows"] if r.get("key") == "operations"))
        # No raw identities in the seed even in unused database pages.
        self.assertNotIn(b"private-A", self.seed.read_bytes())
        self.assertNotIn(b"private-B", self.seed.read_bytes())

    def test_install_resume_missing_span_and_key_mismatch(self):
        path = self.root / "statistics.db"
        args = SimpleNamespace(seed=self.seed, db=path, key_file=self.key)
        cli.install(args)
        cli.install(args)
        key = cli.load_key(self.key)
        with (
            closing(cli.connect_target(path, key)) as dest,
            closing(stats.read_only(self.args.live_db)) as src,
        ):
            for _ in range(2):
                stats.append_activity(
                    dest, src, self.end, self.end + 60, "sessions", key, minute_since=self.end
                )
            stats.append_activity(
                dest, src, self.end + 3600, self.end + 7200, "sessions", key, minute_since=self.end
            )
            self.assertEqual(
                dest.execute(
                    "SELECT SUM(ops) FROM activity_buckets WHERE grain='month' AND game=''"
                ).fetchone(),
                (8,),
            )
        custom = stats.report(path, "overview", self.end, self.end + 7200)
        self.assertIn("缺失", custom["coverage"])
        self.assertEqual(next(r["value"] for r in custom["rows"] if r.get("key") == "operations"), 1)
        with self.assertRaises(ValueError):
            cli.connect_target(path, b"x" * 32)
        with self.assertRaises(ValueError):
            cli.connect_target(self.args.live_db, key, create=True)
        self.assertFalse(path.stat().st_mode & 0o077)

    def test_repair_only_gap_and_rebuild_derived_days(self):
        path = self.root / "statistics.db"
        cli.install(SimpleNamespace(seed=self.seed, db=path, key_file=self.key))
        # A later collector finished while the first hour following the seed
        # was no longer retained. A backup overlaps both already-sealed edges.
        recovery = self.root / "recovery.db"
        source(
            recovery,
            [
                (self.end - 120, "eco", "human", "private-A"),
                (self.end + 15, "eco", "human", "new-person"),
                (self.end + 75, "eco", "ai", "private-A"),
                (self.end + 3660, "eco", "ai", "late"),
                (self.end + 7600, "eco", "ai", "outside"),
            ],
        )
        key = cli.load_key(self.key)
        with closing(cli.connect_target(path, key)) as db, closing(stats.read_only(recovery)) as src:
            stats.append_activity(
                db, src, self.end + 3600, self.end + 7200, "recent", key, minute_since=self.end
            )
        args = SimpleNamespace(
            source_db=recovery,
            source_name="repair-A",
            start="2026-10-08 23:59:00",
            until="2026-10-09 02:00:00",
            db=path,
            key_file=self.key,
        )
        cli.repair(args)
        cli.repair(args)
        r = stats.report(path, "overview", self.end, self.end + 7200)
        self.assertNotIn("缺失", r["coverage"])
        self.assertEqual(next(x["value"] for x in r["rows"] if x.get("key") == "operations"), 3)
        with closing(stats.read_only(path)) as db:
            self.assertEqual(
                db.execute(
                    "SELECT SUM(ops) FROM activity_buckets WHERE game='' AND grain='month'"
                ).fetchone()[0],
                10,
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM activity_coverage WHERE source='repair-A'").fetchone()[0],
                1,
            )

    def test_account_snapshots_and_registration_survive_hard_deletion(self):
        key = cli.load_key(self.key)
        account = sqlite3.connect(":memory:")
        self.addCleanup(account.close)
        account.executescript(
            """
            CREATE TABLE toy_users(id INTEGER PRIMARY KEY AUTOINCREMENT,is_ai INTEGER,created_at TEXT,deleted_at TEXT);
            CREATE TABLE account_deletion_jobs(status TEXT);
            CREATE TABLE user_bindings(human_user_id INTEGER,ai_user_id INTEGER);
            INSERT INTO toy_users VALUES(1,0,'2026-09-30',NULL),(2,1,'2026-09-30',NULL),(3,1,'2026-10-01','x');
            INSERT INTO user_bindings VALUES(1,2),(1,3);
            INSERT INTO account_deletion_jobs VALUES('complete');
        """
        )
        with closing(cli.connect_target(self.seed, key)) as dest:
            with dest:
                stats.collect_accounts(dest, account, self.end, 15)
            account.executescript(
                """DELETE FROM toy_users WHERE id=2;
                INSERT INTO account_deletion_jobs VALUES('complete');
                INSERT INTO toy_users VALUES(4,0,'2026-10-02',NULL);"""
            )
            for _ in range(2):
                with dest:
                    stats.collect_accounts(dest, account, self.end + 60, 15)
            self.assertEqual(
                dest.execute(
                    "SELECT registered,existing,humans,ais,bindings FROM account_samples"
                ).fetchone(),
                (5, 2, 2, 0, 0),
            )
            self.assertEqual(
                dest.execute("SELECT SUM(humans),SUM(ais) FROM registrations").fetchone(), (2, 2)
            )
            self.assertEqual(dest.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        account.execute("INSERT INTO toy_users VALUES (5,1,'2026-06-10 12:20:30',NULL)")
        with closing(cli.connect_target(self.seed, key)) as dest, dest:
            stats.collect_accounts(dest, account, self.end + 120, 15)
        before = cli.from_bj("2026-06-10 12:20:00")
        r = stats.report(self.seed, "overview", before, before + 600)
        self.assertEqual(
            r["trend"], [dict(date="2026-06-10", registrations=1, human=None, ai=None, operations=None)]
        )
        monthly = stats.report(self.seed, "overview", self.cut, self.cut + stats.DAY, granularity="month")
        self.assertEqual(monthly["trend"][0]["registrations"], 1)

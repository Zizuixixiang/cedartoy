"""Scheduled feedback expiry uses disposable DBs and real subprocess writes."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cedar_backend import feedback_tickets
from scripts import close_expired_feedback as job


class FeedbackCleanupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="cedartoy-feedback-cleanup-")
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "accounts.db"
        self.now = int(time.time())
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE toy_users(id INTEGER PRIMARY KEY, is_ai INTEGER)")
            conn.execute("INSERT INTO toy_users VALUES (1,0)")
            conn.execute("CREATE TABLE unrelated(value TEXT)")
            conn.execute("INSERT INTO unrelated VALUES ('keep')")
            feedback_tickets.init_schema(conn)

    def seed(self, status="pending", role="player", age=feedback_tickets.AUTO_CLOSE_AFTER):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            created = self.now - age
            tid = conn.execute("""INSERT INTO feedback_tickets
                (ip_hash,category,content,status,internal_note,created_at_epoch,updated_at_epoch,contact_email)
                VALUES ('test','bug','original',?,'private',?,?, 'notice@example.invalid')""",
                (status, created - 86400 if role else created, self.now)).lastrowid
            if role:
                conn.execute("""INSERT INTO feedback_messages
                    (ticket_id,role,content,created_at_epoch) VALUES (?,?,'public',?)""",
                    (tid, role, created))
            return tid

    def snapshot(self):
        with closing(sqlite3.connect(self.db)) as conn:
            names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            tables = {name: conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                      for name in names}
            tables["schema"] = conn.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()
            return tables

    def run_cli(self, *args, db_env=True):
        env = os.environ.copy()
        env.pop("TURTLE_SOUP_DB", None)
        if db_env:
            env["TURTLE_SOUP_DB"] = str(self.db)
        return subprocess.run([sys.executable, str(Path(job.__file__)), *args],
                              env=env, capture_output=True, text=True, timeout=10)

    def test_boundary_matrix_and_history_preserved(self):
        expected = {}
        for status in ("pending", "processing", "closed"):
            # None covers legacy ticket rows with no message; player-only is
            # the normal unanswered submission. Neither requires an admin reply.
            for role in ("admin", "player", None):
                for delta in (-1, 0, 1):
                    tid = self.seed(status, role, feedback_tickets.AUTO_CLOSE_AFTER + delta)
                    expected[tid] = status != "closed" and delta >= 0
        before = self.snapshot()
        with patch.object(job.time, "time", return_value=self.now):
            self.assertEqual(job.cleanup(self.db), sum(expected.values()))
        after = self.snapshot()
        before_tickets, after_tickets = before.pop("feedback_tickets"), after.pop("feedback_tickets")
        self.assertEqual(after, before)  # Includes mail events, cursors, history and other tables.
        for old, new in zip(before_tickets, after_tickets):
            wanted = list(old)
            if expected[old[0]]:
                wanted[7] = "closed"
                wanted[11] = self.now
            self.assertEqual(new, tuple(wanted))
        with patch.object(job.time, "time", return_value=self.now):
            self.assertEqual(job.cleanup(self.db), 0)

    def test_cli_runs_without_requests_and_is_idempotent(self):
        self.seed(age=8 * 86400)
        before = self.snapshot()
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"closed": 1})
        after = self.snapshot()
        self.assertNotEqual(before["feedback_tickets"], after["feedback_tickets"])
        result = self.run_cli("--db", str(self.db), db_env=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"closed": 0})
        self.assertEqual(self.snapshot(), after)

    def test_cli_requires_explicit_existing_absolute_account_db(self):
        missing = self.db.parent / "missing.db"
        for args in ((), ("--db", str(missing)), ("--db", "relative.db")):
            with self.subTest(args=args):
                result = self.run_cli(*args, db_env=False)
                self.assertNotEqual(result.returncode, 0)
        self.assertFalse(missing.exists())
        wrong = self.db.parent / "sessions.db"
        with closing(sqlite3.connect(wrong)) as conn, conn:
            conn.execute("CREATE TABLE unrelated(value TEXT)")
        original = wrong.read_bytes()
        result = self.run_cli("--db", str(wrong))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(wrong.read_bytes(), original)

    def test_missing_feedback_schema_fails_without_migration(self):
        wrong = self.db.parent / "old-accounts.db"
        with closing(sqlite3.connect(wrong)) as conn, conn:
            conn.execute("CREATE TABLE toy_users(id INTEGER)")
        original = wrong.read_bytes()
        result = self.run_cli("--db", str(wrong))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(wrong.read_bytes(), original)

    def test_concurrent_reply_commits_before_cleanup_evaluates_expiry(self):
        tid = self.seed("processing", age=8 * 86400)
        other = self.seed("pending", age=8 * 86400)
        with closing(sqlite3.connect(self.db)) as writer, writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("""INSERT INTO feedback_messages(ticket_id,role,content,created_at_epoch)
                VALUES (?,'player','recent reply',?)""", (tid, self.now))
            writer.execute("UPDATE feedback_tickets SET status='pending' WHERE id=?", (tid,))
            proc = subprocess.Popen([sys.executable, str(Path(job.__file__)), "--db", str(self.db)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    proc.communicate(timeout=0.2)
                writer.commit()
                out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, err)
                self.assertEqual(json.loads(out), {"closed": 1})
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate()
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(dict(conn.execute("SELECT id,status FROM feedback_tickets")),
                             {tid: "pending", other: "closed"})


if __name__ == "__main__":
    unittest.main()

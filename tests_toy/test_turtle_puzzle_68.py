import hashlib
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from scripts import fix_turtle_puzzle_68 as fix


class TurtlePuzzle68Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "soup.db"
        self.backup = self.path.with_name("before.db")
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE puzzles (id INTEGER PRIMARY KEY, title, surface, enabled, answer);
            CREATE TABLE rooms (id TEXT PRIMARY KEY, puzzle_id, answer);
            CREATE TABLE judge_audit_logs (room_id, score);
            INSERT INTO puzzles VALUES (69, '其他题', '其他题面', 1, '其他汤底');
            INSERT INTO judge_audit_logs VALUES ('test-room', 15);
        """)
        self.db.execute("INSERT INTO puzzles VALUES (68, '秘密', ?, 1, ?)", (fix.SURFACE, fix.OLD_ANSWER))
        self.db.execute("INSERT INTO rooms VALUES ('test-room', 68, ?)", (fix.OLD_ANSWER,))
        self.db.commit()

    def test_snapshot_precise_update_and_idempotence(self):
        # Fingerprint of the complete answer read from puzzle 68 before migration.
        self.assertEqual(hashlib.sha256(fix.OLD_ANSWER.encode()).hexdigest(),
                         "957c68c1f2aa3b7f9b072636fcf658e67178013dac5f41473c6951b79936e65c")
        before = list(self.db.iterdump())
        self.assertTrue(fix.migrate(self.path, self.backup))
        with closing(sqlite3.connect(self.backup)) as snapshot:
            self.assertEqual(list(snapshot.iterdump()), before)
            self.assertEqual(snapshot.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            snapshot.execute("UPDATE puzzles SET answer = ? WHERE id = 68", (fix.NEW_ANSWER,))
            self.assertEqual(list(self.db.iterdump()), list(snapshot.iterdump()))
        self.assertEqual(self.backup.stat().st_mode & 0o077, 0)
        marker = "【隐藏后台设定】"
        self.assertEqual(fix.NEW_ANSWER.split(marker)[0], fix.OLD_ANSWER.split(marker)[0])
        self.assertFalse(fix.migrate(self.path, self.backup))
        with closing(sqlite3.connect(self.backup)) as snapshot:
            self.assertEqual(list(snapshot.iterdump()), before)
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    def test_refuse_drift_or_missing_puzzle(self):
        for edit in [
            "UPDATE puzzles SET title = '其他题' WHERE id = 68",
            "UPDATE puzzles SET surface = surface || '改' WHERE id = 68",
            "UPDATE puzzles SET enabled = 0 WHERE id = 68",
            "UPDATE puzzles SET answer = '改' || answer WHERE id = 68",
            "UPDATE puzzles SET answer = answer || '改' WHERE id = 68",
            "DELETE FROM puzzles WHERE id = 68",
        ]:
            with self.subTest(edit=edit):
                self.db.execute(edit)
                self.db.commit()
                before = list(self.db.iterdump())
                with self.assertRaises(ValueError):
                    fix.migrate(self.path, self.backup)
                self.assertEqual(list(self.db.iterdump()), before)
                self.assertFalse(self.backup.exists())
                self.db.execute("INSERT OR REPLACE INTO puzzles VALUES (68, '秘密', ?, 1, ?)",
                                (fix.SURFACE, fix.OLD_ANSWER))
                self.db.commit()

    def test_backup_collision_and_missing_source(self):
        before = list(self.db.iterdump())
        self.backup.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            fix.migrate(self.path, self.backup)
        self.assertEqual(list(self.db.iterdump()), before)
        self.assertEqual(self.backup.read_bytes(), b"existing")
        missing = self.path.with_name("missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            fix.migrate(missing, self.backup)
        self.assertFalse(missing.exists())

    def test_failed_update_rolls_back_and_keeps_valid_snapshot(self):
        self.db.executescript("""
            CREATE TRIGGER reject_update AFTER UPDATE ON puzzles BEGIN
                SELECT RAISE(FAIL, 'reject update');
            END;
        """)
        before = list(self.db.iterdump())
        with self.assertRaisesRegex(sqlite3.IntegrityError, "reject update"):
            fix.migrate(self.path, self.backup)
        self.assertEqual(list(self.db.iterdump()), before)
        with closing(sqlite3.connect(self.backup)) as snapshot:
            self.assertEqual(list(snapshot.iterdump()), before)

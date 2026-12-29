"""Only synthetic archives, account tokens and a disposable application key."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from tests_toy.tarot_server_test_bootstrap import install_missing_optional_game_stubs

install_missing_optional_game_stubs()
import admin_dashboard
import server
from cedar_backend import annual
from scripts.annual_reports import _publish


class AdminAnnualTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.path = root / "accounts.db"
        self.key = root / "key"
        self.key.write_bytes(os.urandom(32))
        self.key.chmod(0o600)
        for p in (patch.dict(os.environ, DEEPTALK_SAVE_KEY_FILE=str(self.key), WAKE_AUTHOR_USER_IDS="3"),
                  patch.multiple(server, TURTLE_DB_PATH=self.path, TOY_SECRET="isolated-admin-annual")):
            p.start()
            self.addCleanup(p.stop)
        self.db = db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE toy_users(id INTEGER PRIMARY KEY, is_admin, is_ai, deleted_at, last_active_at);
            INSERT INTO toy_users(id,is_admin,is_ai) VALUES (1,1,0),(2,0,0),(3,0,0);
            CREATE TABLE user_bindings(id INTEGER PRIMARY KEY,human_user_id,ai_user_id);
        """)
        annual.install(db)
        self.reports = [(uid, 2026, ai, "PRIVATE_PROFILE", "PRIVATE_REPORT")
                        for uid, ai in [(2, 0), (30, 1), (40, 1), (50, 1), (60, 1)]]
        db.executemany("INSERT INTO annual_reports VALUES(?,?,?,?,?)", self.reports)
        db.executescript("""
            INSERT INTO annual_years VALUES(2026,0),(2027,0);
            INSERT INTO annual_early(year,as_of) VALUES(2026,'2026-12-30');
            INSERT INTO annual_reports VALUES(2,2027,0,'pending',NULL);
            INSERT INTO annual_pairs VALUES
                ('private-a',2026,1,2,30), ('private-b',2026,2,2,40),
                ('private-c',2026,3,2,50), ('private-d',2026,4,2,60),
                ('preview-isolated',2026,5,2,70), ('pending',2027,1,2,30);
            INSERT INTO annual_entries VALUES
                ('private-a','letter','human',1,1,'PRIVATE_LETTER'),
                ('private-a','letter','ai',1,0,'PRIVATE_DRAFT'),
                ('private-c','choice','ai',1,0,'NOT_SUBMITTED'),
                ('preview-isolated','choice','ai',1,1,'PREVIEW_ONLY'),
                ('pending','choice','ai',1,1,'UNPUBLISHED');
        """)

    def choose(self, pair, role, game, name):
        with self.db as db:
            row = db.execute("SELECT * FROM annual_pairs WHERE pair=?", (pair,)).fetchone()
            return annual._exchange(db, row, role, "choice", "choose",
                                    {"favorite": game}, [{"id": game, "name": name}])

    def get(self, query="", uid=1, status=200):
        handler = object.__new__(server.CedarToyHandler)
        handler.path = "/api/admin/activity?view=annual" + query
        handler.command = "GET"
        handler.request_version = "HTTP/1.1"
        handler.requestline = f"GET {handler.path} HTTP/1.1"
        handler.client_address = ("127.0.0.1", 0)
        handler.wfile = io.BytesIO()
        handler.headers = {}
        if uid:
            token = server._create_account_jwt({"id": uid, "username": "PRIVATE_USER"})
            handler.headers["Authorization"] = "Bearer " + token
        with redirect_stdout(io.StringIO()) as log:
            handler.do_GET()
        headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        self.assertIn(b"Cache-Control: no-cache, no-store", headers)
        self.assertEqual(int(headers.split()[1]), status)
        self.assertNotRegex(log.getvalue(), "private-|PRIVATE|user_id|pair=|game=")
        self.assertNotRegex(body.decode(), "private-|PRIVATE|dtenc:|PREVIEW_ONLY|NOT_SUBMITTED")
        return json.loads(body)

    def test_only_admin_and_only_year(self):
        self.assertTrue(server._can_view_game_stats("wake", 3))
        with patch.object(admin_dashboard, "annual_favorites") as count:
            self.get(uid=None, status=401)
            for uid in (2, 3):
                self.get(uid=uid, status=403)
            for extra in ("user_id=2", "pair=private-a", "game=eco", "range=7d", "format=csv",
                          "year=2026&year=2026", "year=", "year=abc", "view=panel"):
                self.get("&" + extra, status=400)
            count.assert_not_called()
        self.get("&year=2027", status=400)

    def test_early_one_sided_retries_same_id_and_archive(self):
        for _ in range(2):
            self.assertFalse(self.choose("private-a", "human", "eco", "旧名")["unlocked"])
        self.assertEqual(self.get()["totals"], dict(total=1, human=1, ai=0, same_pairs=0))
        self.choose("private-a", "ai", "eco", "新名")
        self.choose("private-b", "human", "eco", "同名")
        self.choose("private-b", "ai", "duel", "同名")
        self.choose("private-c", "human", "eco", "同名")
        self.choose("private-d", "ai", "retired", "已下架游戏")
        before = self.path.read_bytes()
        data = self.get()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(data, dict(year=2026, years=[2026], games=[
            dict(game="eco", name="瓶中生态", total=4, human=3, ai=1, same_pairs=1),
            dict(game="duel", name="双弈", total=1, human=0, ai=1, same_pairs=0),
            dict(game="retired", name="已下架游戏", total=1, human=0, ai=1, same_pairs=0),
        ], totals=dict(total=6, human=3, ai=3, same_pairs=1)))
        with self.db as db:
            db.execute("UPDATE annual_early SET frozen=1")
            db.execute("INSERT INTO annual_final_profiles SELECT user_id,year,is_ai,profile FROM annual_reports WHERE year=2026")
        self.assertEqual(self.get(), data)
        roster = {uid: ai for uid, _, ai, *_ in self.reports}
        for _ in range(2):
            _publish(self.db, 2026, "frozen", roster, self.reports, None)
            self.assertEqual(self.get(), data)
        with self.db as db:
            db.execute("DELETE FROM annual_pairs WHERE year=2027")
            db.execute("UPDATE annual_years SET published=1 WHERE year=2027")
            db.execute("UPDATE annual_reports SET report='{}' WHERE year=2027")
        self.assertEqual(self.get(), dict(year=2027, years=[2027, 2026], games=[],
                                          totals=dict(total=0, human=0, ai=0, same_pairs=0)))
        self.assertEqual(self.get("&year=2026"), dict(data, years=[2027, 2026]))

    def test_no_reports_and_unavailable(self):
        self.assertEqual(self.get()["games"], [])
        with self.db as db:
            db.execute("UPDATE annual_early SET enabled=0")
        self.get(status=503)
        with self.db as db:
            db.execute("DELETE FROM annual_early")
        self.assertIsNone(self.get()["year"])
        with self.db as db:
            db.execute("DROP TABLE annual_entries")
        self.get(status=503)

    def test_unreadable_submission_fails_entire_summary(self):
        self.choose("private-a", "ai", "soup", "旧汤")
        self.choose("private-a", "human", "turtle_soup", "汤")
        self.assertEqual(self.get()["games"], [
            dict(game="turtle_soup", name="海龟汤", total=2, human=1, ai=1, same_pairs=1)])
        with self.db as db:
            db.execute("INSERT INTO annual_entries VALUES('private-d','choice','human',1,1,'PRIVATE_BROKEN')")
        with self.assertNoLogs(level="WARNING"):
            error = self.get(status=503)
            self.assertEqual(set(error), {"error"})
            self.assertNotIn("PRIVATE", str(error))
            self.key.unlink()
            self.assertEqual(self.get(status=503), error)

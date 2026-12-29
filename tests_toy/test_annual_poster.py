"""Run the real MCP and HTTP dispatchers against the synthetic annual fixtures."""
from datetime import datetime, timedelta
import io
import json
import sqlite3
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from tests_toy import test_annual as fixture
from cedar_backend import annual, annual_poster as poster, annual_preview


class PosterTests(unittest.TestCase):
    def setUp(self):
        self.case = fixture.AnnualTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        links = patch.object(poster, "_links", {})
        links.start()
        self.addCleanup(links.stop)

    def request(self, path, method="POST", token=None, payload=None, **headers):
        h = object.__new__(fixture.server.CedarToyHandler)
        h.path, h.client_address = path, ("127.0.0.1", 12345)
        body = json.dumps(payload if payload is not None else {"token": token}).encode()
        h.headers = {"Content-Length": str(len(body)), "Content-Type": "application/json",
                     "Origin": poster.ORIGIN, "Sec-Fetch-Site": "same-origin", **headers}
        h.rfile, h.wfile = io.BytesIO(body), io.BytesIO()
        reply = {}
        h.send_response = lambda code, *_: setattr(h, "code", code)
        h.send_header = lambda k, v: reply.update({k: v})
        h.end_headers = lambda: None
        getattr(h, "do_" + method)()
        self.assertEqual(reply["Cache-Control"], "no-store")
        self.assertEqual(reply["Referrer-Policy"], "no-referrer")
        if path.startswith(poster.API):
            self.assertNotIn("Access-Control-Allow-Origin", reply)
        return h.code, reply, h.wfile.getvalue()

    def issue(self, uid=30, **params):
        result = self.case.mcp(uid, "poster", **params)
        self.assertEqual(set(result), {"url", "expires_at"})
        link = urlsplit(result["url"])
        self.assertEqual(link.geturl().split("#")[0], "https://toy.cedarstar.org/annual/poster")
        self.assertRegex(link.fragment, "^[A-Za-z0-9_-]{43}$")
        return link.fragment, datetime.fromisoformat(result["expires_at"])

    def read(self, token, status=200, **headers):
        code, reply, body = self.request(poster.API, token=token, **headers)
        self.assertEqual(code, status)
        if status == 200:
            self.assertTrue(0 < int(reply["X-Poster-TTL-Ms"]) <= 900000)
        else:
            self.assertEqual(body, b"{}")
        return json.loads(body)

    def test_own_only_read_only_and_expiry(self):
        self.case.publish()
        code, headers, html = self.request(poster.PAGE, "GET")
        self.assertEqual(code, 200)
        self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
        self.assertIn(b"openSharedPoster", html)
        self.request(poster.API, "OPTIONS")
        key, deadline = self.issue(user_id=40, player_id="40", pair="other", include=True)
        self.assertEqual(deadline.isoformat(), "2027-01-01T00:15:00+08:00")
        second, _ = self.issue(path=True, year=2026)
        self.assertNotEqual(key, second)
        data = self.read(key, Authorization="Bearer " + self.case.tokens[40])
        self.assertEqual(data["profile"]["name"], "月亮🌙")
        self.assertEqual(self.read(second), data)
        self.assertEqual(self.read(self.issue(40)[0])["profile"]["name"], "星星✨")
        with sqlite3.connect(self.case.accounts) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM annual_pairs").fetchone()[0], 0)
        self.assertNotIn(key, repr(poster._links))
        annual.datetime.now.return_value = deadline - timedelta(seconds=1)
        self.assertEqual(self.read(key), data)
        annual.datetime.now.return_value = deadline
        self.read(key, 404)
        self.issue()
        self.assertEqual(len(poster._links), 1)

    def test_mcp_post_path_precedence_and_private_headers(self):
        self.case.publish()
        args = {"game": "annual", "action": "poster", "params": {"year": 2026, "user_id": 40}}
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "play", "arguments": args}}
        code, _, body = self.request("/" + self.case.tokens[30], payload=call,
                                     Authorization="Bearer " + self.case.tokens[40],
                                     Host="example.org")
        self.assertEqual(code, 200)
        result = json.loads(json.loads(body)["result"]["content"][0]["text"])
        self.assertEqual(set(result), {"url", "expires_at"})
        self.assertTrue(result["url"].startswith("https://toy.cedarstar.org/annual/poster#"))
        self.assertEqual(self.read(urlsplit(result["url"]).fragment)["profile"]["name"], "月亮🌙")

    def test_no_implicit_links_or_pending_access(self):
        self.case.mcp(30, "poster", error=True)
        self.case.generate()
        self.assertTrue(self.case.mcp(30, "report")["pending"])
        self.case.mcp(30, "poster", error=True)
        self.case.publish()
        for uid in (None, 21):
            self.case.mcp(uid, "poster", error=True)
        self.case.web(21, "poster", 403)
        self.case.web(30, "poster", 403)
        for year in (2025, 2027, "2026", True):
            self.case.mcp(30, "poster", error=True, year=year)
        report = self.case.mcp(30, "report")
        self.assertFalse({"url", "poster", "expires_at"} & report.keys())
        self.assertFalse(poster._links)
        key, _ = self.issue()
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("UPDATE annual_years SET published=0")
        self.case.mcp(30, "poster", error=True)
        self.read(key, 404)
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("UPDATE annual_years SET published=1")
        key, _ = self.issue()
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("UPDATE toy_users SET deletion_requested_at_epoch=1 WHERE id=30")
        self.read(key, 404)
        self.case.mcp(30, "poster", error=True)

    def test_transport_cache_bound_and_unknown_tokens(self):
        self.case.publish()
        with patch.object(poster, "LIMIT", 1):
            key, _ = self.issue()
            self.case.mcp(40, "poster", error=True)
            for token in (None, {}, "", "a" * 43, key + "a", "a" * 300):
                self.read(token, 404)
            for headers in ({"Origin": "https://example.org"}, {"Sec-Fetch-Site": "cross-site"},
                            {"Content-Type": "text/plain"}, {"Transfer-Encoding": "chunked"},
                            {"Content-Length": "invalid"}):
                self.read(key, 404, **headers)
            self.assertEqual(self.request(poster.API + "?token=ignored", token=key)[0], 404)
            self.read(key, Origin="null")
            self.read(key, 404, Origin="null", **{"Sec-Fetch-Site": "cross-site"})

    def test_expiry_while_rechecking_access(self):
        self.case.publish()
        key, deadline = self.issue()
        original = poster._snapshot

        def delayed(*args):
            data = original(*args)
            annual.datetime.now.return_value = deadline
            return data

        with patch.object(poster, "_snapshot", delayed):
            self.read(key, 404)

    def test_only_printed_fields_even_with_unlocked_letters(self):
        self.case.publish()
        pair = self.case.mcp(30, "report")["partners"][0]["pair"]
        args = dict(pair=pair, year=2026, revision=0, confirm=True)
        self.case.mcp(30, "save", text="私密草稿", revision=0, year=2026, pair=pair)
        before = self.read(self.issue()[0])
        self.assertNotIn("私密草稿", json.dumps(before, ensure_ascii=False))
        self.case.web(21, "submit", text="私密来信", **args)
        args["revision"] = 1
        self.case.mcp(30, "submit", text="私密回信", **args)
        self.assertTrue(self.case.web(21, "status", year=2026, pair=pair)["letter"]["unlocked"])
        self.assertEqual(self.read(self.issue()[0]), before)
        with sqlite3.connect(self.case.accounts) as db:
            profile, report = map(json.loads, db.execute(
                "SELECT profile,report FROM annual_reports WHERE user_id=30").fetchone())
            profile.update(token="私密", user_id=30)
            report.update(draft="私密", choice="私密", partners=[{"name": "私密"}],
                          months=[dict(month=11, active_days=3), dict(month=12, active_days=4, top="私密")])
            report["games"][0]["secret"] = "私密"
            report["games"].append(dict(id="private", name="私密", days=1))
            report["highlights"]["mind"]["answers"] = ["私密"]
            report["highlights"]["duel"] = dict(finished=2, wins=1, opponent="私密")
            db.execute("UPDATE annual_reports SET profile=?,report=? WHERE user_id=30",
                       (json.dumps(profile), json.dumps(report)))
        data = self.read(self.issue()[0])
        self.assertEqual(set(data), {"year", "profile", "active_days", "game_count", "games",
                                     "title", "highlights", "peak_month", "months"})
        self.assertEqual(set(data["profile"]), {"name", "avatar", "joined", "days_here", "rank",
                                                "category_rank", "is_ai"})
        self.assertEqual(len(data["games"]), 3)
        self.assertTrue(all(set(row) == {"name", "days", "record"} for row in data["games"]))
        self.assertEqual(data["months"], [{"month": 12, "active_days": 4}])
        self.assertEqual(data["highlights"]["duel"], {"finished": 2, "wins": 1})
        for value in ("私密", fixture.LONG_NAME, pair, self.case.tokens[30]):
            self.assertNotIn(value, json.dumps(data, ensure_ascii=False))

    def test_preview_revocation_and_cutover(self):
        self.case.main_games()
        self.case.prepare_preview()
        self.case.mcp(40, "poster", error=True)
        self.case.mcp(30, "poster", year=2027, error=True)
        key, _ = self.issue()
        data = self.read(key)
        self.assertEqual(data["preview"], {"as_of": "2026-12-30 23:59"})
        self.assertNotIn(fixture.LONG_NAME, json.dumps(data, ensure_ascii=False))
        self.case.allow_file.unlink()
        self.read(key, 404)
        self.case.allow_file.write_text(json.dumps(self.case.allow))
        self.read(key, 404)
        annual.datetime.now.return_value = annual_preview.OPEN - timedelta(seconds=30)
        key, deadline = self.issue()
        self.assertEqual(deadline, annual_preview.OPEN)
        self.read(key)
        self.case.collect(self.case.cutoff, fixture.END)
        self.case.generate(2026, fixture.END)
        annual.datetime.now.return_value = annual_preview.OPEN
        self.read(key, 404)
        self.assertNotIn("preview", self.read(self.issue()[0]))

    def test_preview_unbind(self):
        self.case.main_games()
        self.case.prepare_preview()
        key, _ = self.issue()
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE ai_user_id=30")
        self.read(key, 404)
        self.case.mcp(30, "poster", error=True)

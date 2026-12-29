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
        self.case.mcp(30, "poster", pair="other", error=True)
        key, deadline = self.issue(user_id=40, player_id="40", _scope={"letters": True})
        self.assertEqual(deadline.isoformat(), "2027-01-01T00:15:00+08:00")
        second, _ = self.issue(path=True, year=2026)
        self.assertNotEqual(key, second)
        data = self.read(key, Authorization="Bearer " + self.case.tokens[40])
        self.assertEqual(data["profile"]["name"], "月亮🌙")
        self.assertIsInstance(data["badges"], list)
        self.assertNotIn("letters", data)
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
        for invalid in (0, 1, None, "false", []):
            self.case.mcp(30, "poster", error=True, include_letters=invalid)
        # Explicitly exercise the legacy archive shape even after generator updates.
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("UPDATE annual_reports SET report=json_remove(report, '$.badges', '$._pair_badges')")
        report = self.case.mcp(30, "report")
        self.assertNotIn("badges", report)
        self.assertNotIn("badges", report["partners"][0])
        human = self.case.web(21, "report")
        self.assertEqual(human["badges"], [])
        self.assertEqual(human["partners"][0]["badges"], [])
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
        with patch.object(annual, "Cipher", side_effect=AssertionError):
            early, _ = self.issue()
            before = self.read(early)
            self.assertNotIn("letters", before)
        self.assertNotIn("私密草稿", json.dumps(before, ensure_ascii=False))
        self.case.web(21, "submit", text="私密来信", **args)
        with patch.object(annual, "Cipher", side_effect=AssertionError):
            self.assertEqual(self.read(self.issue()[0]), before)
        args["revision"] = 1
        self.case.mcp(30, "submit", text="私密回信", **args)
        self.assertTrue(self.case.web(21, "status", year=2026, pair=pair)["letter"]["unlocked"])
        key, _ = self.issue()
        letters = dict(text="私密回信", peer_text="私密来信", peer_name=fixture.LONG_NAME)
        self.assertEqual(self.read(key), dict(before, letters=letters))
        self.assertEqual(self.read(self.issue(include_letters=True, pair=pair)[0]), dict(before, letters=letters))
        for private in (*letters.values(), key, pair):
            self.assertNotIn(private, repr(poster._links))
        with patch.object(annual, "Cipher", side_effect=AssertionError):
            self.assertEqual(self.read(early), before)
            self.assertEqual(self.read(self.issue(include_letters=False)[0]), before)
        with sqlite3.connect(self.case.accounts) as db:
            profile, report = map(json.loads, db.execute(
                "SELECT profile,report FROM annual_reports WHERE user_id=30").fetchone())
            profile.update(token="私密", user_id=30)
            report.update(draft="私密", choice="私密", partners=[{"name": "私密"}],
                          letters={"text": "私密"}, badges=[{"name": {"token": "私密"}, "reason": "私密"}],
                          months=[dict(month=11, active_days=3), dict(month=12, active_days=4, top="私密")])
            report["games"][0]["secret"] = "私密"
            report["games"].append(dict(id="private", name="私密", days=1))
            report["highlights"]["mind"]["answers"] = ["私密"]
            report["highlights"]["duel"] = dict(finished=2, wins=1, opponent="私密")
            db.execute("UPDATE annual_reports SET profile=?,report=? WHERE user_id=30",
                       (json.dumps(profile), json.dumps(report)))
        data = self.read(self.issue(include_letters=False)[0])
        self.assertEqual(set(data), {"year", "profile", "active_days", "game_count", "games", "badges",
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

    def test_early_formal_links_pin_batch_and_reveals(self):
        c = self.case
        c.main_games()
        c.prepare_preview()
        private, _ = self.issue()
        c.early()
        self.read(private,404)
        stamp = "2026-12-30 23:59:00"
        issued = c.mcp(30,"poster",path=True)
        self.assertEqual(issued["as_of"],stamp)
        key = urlsplit(issued["url"]).fragment
        data = self.read(key)
        self.assertEqual(data["as_of"],stamp)
        self.assertNotIn("preview",data)
        args = dict(year=2026,pair=c.mcp(30,"report")["partners"][0]["pair"])
        c.web(21,"submit",text="正式",revision=0,confirm=True,**args)
        c.mcp(30,"submit",text="互寄",revision=0,confirm=True,**args)
        self.assertNotIn("letters",self.read(key))
        annual.datetime.now.return_value = annual_preview.OPEN - timedelta(seconds=10)
        fresh = urlsplit(c.mcp(30,"poster",**args)["url"]).fragment
        self.assertEqual(self.read(fresh)["letters"]["peer_text"],"正式")
        annual.datetime.now.return_value = annual_preview.OPEN
        self.assertIn("等待",c.generate())
        self.assertEqual(self.read(fresh)["as_of"],stamp)
        c.collect(c.cutoff,fixture.END)
        c.generate()
        self.read(fresh,404)
        final = self.read(self.issue()[0])
        self.assertEqual(final["letters"]["peer_text"],"正式")
        self.assertNotIn("as_of",final)

    def test_preview_unbind(self):
        self.case.main_games()
        self.case.prepare_preview()
        key, _ = self.issue()
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE ai_user_id=30")
        self.read(key, 404)
        self.case.mcp(30, "poster", error=True)

    def publish_with_times(self):
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("ALTER TABLE user_bindings ADD COLUMN created_at TEXT")
            db.execute("UPDATE user_bindings SET created_at='2026-10-01 12:00:00'")
        self.case.publish()

    def unlock(self, pair, *, human=21, ai=30, label="甲", year=2026):
        args = dict(pair=pair, year=year, revision=0, confirm=True)
        self.case.mcp(ai, "submit", text=label + "小机", **args)
        self.case.web(human, "submit", text=label + "人类", **args)

    def add_badges(self, *, preview=False):
        # Only synthetic archives. Both machines have the same display name in preview.
        def add(own, uid):
            own["badges"] = [dict(name=f"个人{uid}", reason=f"原因{uid}", token="内部"),
                             dict(name="同名", reason="个人原因"), None,
                             dict(name="内部", reason={"user_id": 21})]
            own["_pair_badges"] = {
                f"{key}|2026-10-01 12:00:00": [dict(name=name, reason="共同原因", binding_id=1),
                                              dict(name="同名", reason="共同原因")]
                for key, name in (("1|21|30", "第一对"), ("2|21|40", "第二对"), ("3|16|30", "第三对"),
                                  ("9|21|30", "错误编号"), ("1|16|30", "错误人类"), ("1|21|40", "错误小机"))}
            own["_pair_badges"]["1|21|30|2026-10-01 12:00:00 "] = [dict(name="空格", reason="原样")]
            own["letters"] = {"text": "内部"}
            own["binding_id"] = 1

        if preview:
            with sqlite3.connect(self.case.snapshot) as db:
                data = json.loads(db.execute("SELECT payload FROM snapshot").fetchone()[0])
                add(data["human"], 21)
                for row in data["bindings"]:
                    add(row["ai"], row["ai_id"])
                db.execute("UPDATE snapshot SET payload=?,checksum=?", fixture.preview_job._encode(data))
        else:
            with sqlite3.connect(self.case.accounts) as db:
                for uid, raw in db.execute("SELECT user_id,report FROM annual_reports").fetchall():
                    report = json.loads(raw)
                    add(report, uid)
                    db.execute("UPDATE annual_reports SET report=? WHERE user_id=?", (json.dumps(report), uid))

    def test_gold_order_in_mcp_and_shared_poster(self):
        self.publish_with_times()
        personal = [dict(name="个人甲", reason="甲"),
                    dict(name="个人纪录", reason="并列第一", gold=True, tied=True, value=3),
                    dict(name="个人乙", reason="乙"),
                    dict(name="开服元老", reason="全站注册前 100 名，你是第 4 位", gold=True)]
        paired = [dict(name="双人甲", reason="甲"),
                  dict(name="双人纪录", reason="第一", gold=True, tied=False, value=5),
                  dict(name="双人乙", reason="乙")]
        with sqlite3.connect(self.case.accounts) as db:
            raw = db.execute("SELECT report FROM annual_reports WHERE user_id=30").fetchone()[0]
            row = json.loads(raw)
            row.update(badges=personal, _pair_badges={"1|21|30|2026-10-01 12:00:00": paired})
            source = json.dumps(row)
            db.execute("UPDATE annual_reports SET report=? WHERE user_id=30", (source,))
        report = self.case.mcp(30, "report")
        self.assertEqual(report["badges"], [personal[i] for i in (1,3,0,2)])
        self.assertEqual(report["partners"][0]["badges"], [paired[i] for i in (1,0,2)])
        data = self.read(self.issue()[0])
        self.assertEqual(data["gold"], ["个人纪录","开服元老","双人纪录"])
        self.assertEqual(data["badges"], data["gold"] + ["个人甲","个人乙","双人甲","双人乙"])
        with sqlite3.connect(self.case.accounts) as db:
            self.assertEqual(db.execute("SELECT report FROM annual_reports WHERE user_id=30").fetchone()[0], source)

    def check_badges(self):
        human = self.case.web(21, "report")
        self.assertEqual(human["badges"], [dict(name="个人21", reason="原因21"),
                                           dict(name="同名", reason="个人原因")])
        for i, (uid, shared) in enumerate(((30, "第一对"), (40, "第二对"))):
            peer = human["partners"][i]
            self.assertEqual(set(peer), {"name", "pair", "badges"})
            self.assertEqual(peer["badges"], [dict(name=shared, reason="共同原因"),
                                              dict(name="同名", reason="共同原因")])
            machine = self.case.mcp(uid, "report")
            self.assertEqual(machine["badges"], [dict(name=f"个人{uid}", reason=f"原因{uid}"),
                                                 dict(name="同名", reason="个人原因")])
            self.assertEqual(machine["partners"], [dict(name=fixture.LONG_NAME, pair=peer["pair"],
                                                        badges=peer["badges"])])
            data = self.read(self.issue(uid)[0])
            self.assertEqual(data["badges"], [f"个人{uid}", "同名", shared])
            self.assertEqual(data.get("title"), machine.get("title"))
            self.assertNotIn("letters", data)
            self.assertNotIn("reason", str(data))
            self.assertNotIn("原因", str(data))
            for value in ("个人21", "原因21", "内部", "binding_id", "_pair_badges", "bound_at"):
                self.assertNotIn(value, str(machine))
                self.assertNotIn(value, str(data))
        for value in ("个人30", "个人40", "内部", "binding_id", "_pair_badges", "bound_at", "错误"):
            self.assertNotIn(value, str(human))
        return [p["pair"] for p in human["partners"]]

    def test_formal_exact_badge_binding_and_read_only_issue(self):
        self.publish_with_times()
        self.add_badges()
        before, _ = self.issue()
        with sqlite3.connect(self.case.accounts) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM annual_pairs").fetchone()[0], 0)
        pair, other = self.check_badges()
        self.assertEqual(self.read(before)["badges"], ["个人30", "同名", "第一对"])
        self.unlock(pair)
        with_letters, _ = self.issue()
        self.assertEqual(self.read(with_letters)["letters"]["text"], "甲小机")
        no_letters, _ = self.issue(include_letters=False)
        self.case.mcp(30, "poster", pair=other, error=True)
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("UPDATE user_bindings SET created_at=created_at||' ' WHERE id=1")
        for token in (before, with_letters, no_letters):
            self.read(token, 404)
        self.case.mcp(30, "poster", pair=pair, error=True)
        new = self.case.mcp(30, "report")["partners"][0]
        self.assertNotEqual(new["pair"], pair)
        self.assertEqual(new["badges"], [dict(name="空格", reason="原样")])
        self.assertNotIn("letters", self.read(self.issue()[0]))
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE id=1")
            db.execute("INSERT INTO user_bindings VALUES(1,21,30,'2026-12-31')")
        self.assertNotIn("badges", self.case.mcp(30, "report")["partners"][0])
        self.assertEqual(self.case.web(21, "report")["partners"][0]["badges"], [])
        self.assertEqual(self.read(self.issue()[0])["badges"], ["个人30", "同名"])

    def test_multiple_partners_never_guess_or_cross_select(self):
        self.publish_with_times()
        self.add_badges()
        first = self.case.mcp(30, "report")["partners"][0]["pair"]
        self.unlock(first)
        original, _ = self.issue()
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("INSERT INTO user_bindings VALUES(3,16,30,'2026-10-01 12:00:00')")
        # Even before the second pair has a handle or submitted anything.
        self.case.mcp(30, "poster", error=True)
        self.case.mcp(30, "poster", include_letters=False, error=True)
        self.case.mcp(30, "poster", pair=None, error=True)
        partners = self.case.mcp(30, "report")["partners"]
        second = partners[1]["pair"]
        self.assertEqual([b["name"] for b in partners[1]["badges"]], ["第三对", "同名"])
        self.assertNotIn("letters", self.read(self.issue(pair=second)[0]))
        self.unlock(second, human=16, label="乙")
        self.assertEqual(self.read(original)["letters"]["text"], "甲小机")
        selected, _ = self.issue(pair=second)
        data = self.read(selected)
        self.assertEqual(data["letters"], dict(text="乙小机", peer_text="乙人类", peer_name="空空"))
        self.assertEqual(data["badges"], ["个人30", "同名", "第三对"])
        for secret in ("甲小机", "第一对", fixture.LONG_NAME, second, "个人16"):
            self.assertNotIn(secret, str(data))
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE id=3")
            db.execute("INSERT INTO user_bindings VALUES(3,16,30,'2026-12-31')")
        self.read(selected, 404)
        self.case.mcp(30, "poster", pair=second, error=True)
        self.assertEqual(self.read(original)["letters"]["text"], "甲小机")

    def test_choice_only_and_letter_revocation(self):
        self.publish_with_times()
        pair = self.case.mcp(30, "report")["partners"][0]["pair"]
        args = dict(year=2026, pair=pair, favorite="eco")
        self.case.mcp(30, "choose", **args)
        early, _ = self.issue()
        self.assertNotIn("默契百分百", str(self.case.web(21, "report")))
        choice = self.case.web(21, "choose", **args)["choice"]
        self.assertTrue(choice["unlocked"])
        self.assertEqual(choice["badge"]["name"], "默契百分百")
        self.assertNotIn("默契百分百", self.read(early)["badges"])
        machine = self.case.mcp(30, "report")
        self.assertIn(choice["badge"], machine["partners"][0]["badges"])
        self.assertNotIn("peer_favorite", str(machine))
        self.assertNotIn("默契百分百", str(self.case.mcp(40, "report")))
        before, _ = self.issue()
        self.assertIn("默契百分百", self.read(before)["badges"])
        self.assertEqual(set(self.read(before)["gold"]),
                         {b["name"] for b in machine["badges"]+machine["partners"][0]["badges"] if b.get("gold")})
        self.assertNotIn("letters", self.read(before))
        self.unlock(pair, label="<b>普通文本</b>")
        token, _ = self.issue()
        self.assertEqual(self.read(token)["letters"]["text"], "<b>普通文本</b>小机")
        self.assertNotIn("letters", self.read(before))
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("DELETE FROM annual_entries WHERE pair=? AND role='human' AND kind='letter'", (pair,))
        self.read(token, 404)
        self.assertNotIn("letters", self.read(self.issue()[0]))
        self.assertNotIn("letters", self.read(before))

    def test_year_and_pair_are_pinned(self):
        self.publish_with_times()
        pair = self.case.mcp(30, "report")["partners"][0]["pair"]
        self.unlock(pair)
        annual.datetime.now.return_value = datetime(2028, 1, 1, tzinfo=annual.BJ)
        token, _ = self.issue()
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("INSERT INTO annual_years VALUES(2027,1)")
            db.execute("INSERT INTO annual_reports SELECT user_id,2027,is_ai,profile,report "
                       "FROM annual_reports WHERE year=2026")
        self.case.mcp(30, "poster", pair=pair, year=2027, error=True)
        self.assertNotIn("letters", self.read(self.issue()[0]))
        newer = self.case.mcp(30, "report")["partners"][0]["pair"]
        self.unlock(newer, year=2027, label="乙")
        self.assertEqual(self.read(token)["letters"]["peer_text"], "甲人类")
        self.assertEqual(self.read(self.issue()[0])["letters"]["peer_text"], "乙人类")
        self.assertEqual(self.read(self.issue(year=2026)[0])["letters"]["peer_text"], "甲人类")

    def test_preview_multiple_machines_and_revocation(self):
        self.case.main_games()
        self.case.prepare_preview()
        self.case.build_preview(refresh=True, expand_bindings=True)
        self.add_badges(preview=True)
        pair, other, _ = self.check_badges()
        self.case.mcp(30, "poster", pair=other, error=True)
        self.unlock(other, ai=40, label="乙")
        early, _ = self.issue()
        self.assertNotIn("letters", self.read(early))
        self.unlock(pair)
        first, _ = self.issue()
        second, _ = self.issue(40)
        self.assertEqual(self.read(first)["letters"]["text"], "甲小机")
        self.assertEqual(self.read(second)["letters"]["text"], "乙小机")
        self.assertNotIn("letters", self.read(self.issue(include_letters=False)[0]))
        self.assertNotIn("letters", self.read(early))
        exchange = annual._exchange

        def revoke(*args):
            result = exchange(*args)
            with sqlite3.connect(self.case.accounts) as db:
                db.execute("UPDATE user_bindings SET created_at='rebound' WHERE id=1")
            return result

        with patch.object(annual, "_exchange", side_effect=revoke):
            self.read(first, 404)
        self.read(early, 404)
        self.assertEqual(self.read(second)["letters"]["peer_text"], "乙人类")
        self.assertNotIn("第一对", str(self.case.web(21, "report")["partners"]))

    def test_reused_binding_values_do_not_restore_previous_handle(self):
        self.publish_with_times()
        self.add_badges()
        pair = self.case.mcp(30, "report")["partners"][0]["pair"]
        self.unlock(pair)
        before, _ = self.issue()
        shared_only, _ = self.issue(include_letters=False)
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE id=1")
            db.execute("INSERT INTO user_bindings VALUES(1,21,30,'2026-10-01 12:00:00')")
        new = self.case.mcp(30, "report")["partners"][0]["pair"]
        self.assertNotEqual(new, pair)
        self.assertNotIn("第一对", str(self.case.mcp(30, "report")))
        self.assertNotIn("第一对", str(self.case.web(21, "report")))
        self.assertIn("第二对", str(self.case.web(21, "report")))
        self.assertNotIn("letters", self.read(self.issue()[0]))
        self.unlock(new)
        self.read(before, 404)
        self.read(shared_only, 404)

    def test_unbound_link_never_acquires_a_partner(self):
        self.publish_with_times()
        self.add_badges()
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("DELETE FROM user_bindings WHERE id=1")
        solo, _ = self.issue()
        plain = self.read(solo)
        self.assertEqual(plain["badges"], ["个人30", "同名"])
        self.assertNotIn("letters", plain)
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("INSERT INTO user_bindings VALUES(3,16,30,'2026-10-01 12:00:00')")
        pair = self.case.mcp(30, "report")["partners"][0]["pair"]
        self.unlock(pair, human=16)
        together, _ = self.issue()
        self.assertEqual(self.read(together)["badges"], ["个人30", "同名", "第三对"])
        self.assertEqual(self.read(solo), plain)
        with sqlite3.connect(self.case.accounts) as db:
            db.execute("UPDATE toy_users SET deletion_requested_at_epoch=1 WHERE id=16")
        self.read(together, 404)
        self.assertEqual(self.read(solo), plain)
        self.assertEqual(self.read(self.issue()[0]), plain)

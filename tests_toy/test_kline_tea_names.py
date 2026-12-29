"""Private web display only. Use disposable accounts and an anonymous worker stub."""
import os
import unittest
from unittest.mock import patch

from tests_toy.test_kline_tea import harness, server, tea


class PreviewNames(unittest.TestCase):
    http = harness.JungleAuthorStats.call

    def setUp(self):
        harness.JungleAuthorStats.setUp(self)
        self.stack.enter_context(patch.dict(os.environ, KLINE_TEA_MODE="preview"))
        self.stack.enter_context(patch.object(tea.preview, "config", return_value=(11, os.urandom(32))))
        self.stack.enter_context(patch.object(tea.preview, "RUNTIME", self.db.parent))
        self.stack.enter_context(patch.object(tea.preview, "FEEDBACK_WRITE", self.db.parent / "off"))
        with server._db_connect() as db:
            db.executescript("""
                ALTER TABLE toy_users ADD COLUMN deletion_requested_at_epoch INTEGER;
                ALTER TABLE toy_users ADD COLUMN scheduled_delete_at_epoch INTEGER;
                UPDATE toy_users SET is_admin=1 WHERE id IN (11,13);
                INSERT INTO toy_users(id,username,is_ai,is_admin) VALUES
                    (15,'第二只',1,1),(16,'别家的',1,1),(17,'未授权',1,0);
                CREATE TABLE user_bindings(id INTEGER PRIMARY KEY AUTOINCREMENT,
                    human_user_id INTEGER, ai_user_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
                INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES (11,13),(11,15),(12,16),(11,17);
            """)
        self.first, self.second = tea.preview.roster(server, 11)["members"]
        self.exchange = self.stack.enter_context(patch.object(tea, "exchange"))

    def web(self, path, who=11):
        return self.http(tea.PAGE + "game", who, {"path": path})

    def test_profiles_and_switch_by_id(self):
        a, b = self.first, self.second
        self.exchange.return_value = {"profiles": [b, a]}
        self.assertEqual(self.web("/api/profiles"), (200, {"profiles": [
            dict(b, name="第二只"), dict(a, name="FixtureMachine")]}))
        for profile, name in ((a, "FixtureMachine"), (b, "第二只"), (a, "FixtureMachine")):
            path = "/api/solo/watch?profile_id=" + profile["id"]
            self.exchange.return_value = {"profile": profile, "message": a["name"]}
            self.assertEqual(self.web(path), (200, {"profile": dict(profile, name=name), "message": a["name"]}))
            self.assertEqual(self.exchange.call_args.kwargs["request"], {"path": path})
        for member in (a, b):
            self.assertEqual(member["name"], "小机·" + member["id"][:6])
        for secret in ("Fixture", "第二只", "别家的", "未授权"):
            self.assertNotIn(secret, str(self.exchange.call_args_list))

    def test_history_uses_full_profile_id_only(self):
        a = self.first
        unknown = dict(a, id=a["id"][:-1] + ("0" if a["id"][-1] != "0" else "1"))
        raw = {"profile": a, "profiles": [unknown, self.second], "history": [{"name": a["name"]}]}
        self.exchange.return_value = raw
        status, result = self.web("/api/replays?kind=watch&profile_id=" + a["id"])
        self.assertEqual(status, 200)
        self.assertEqual(result["profile"]["name"], "FixtureMachine")
        self.assertEqual(result["profiles"], [unknown, dict(self.second, name="第二只")])
        self.assertEqual(result["history"], raw["history"])
        self.assertNotEqual(raw["profile"]["name"], "FixtureMachine")

    def test_rename_and_unbind_during_request(self):
        def change(sql):
            with server._db_connect() as db:
                db.execute(sql)
            return {"profile": self.first}

        self.exchange.side_effect = lambda *a, **kw: change("UPDATE toy_users SET username='改名后' WHERE id=13")
        self.assertEqual(self.web("/api/solo/watch"), (200, {"profile": dict(self.first, name="改名后")}))
        self.exchange.side_effect = lambda *a, **kw: change("DELETE FROM user_bindings WHERE ai_user_id=13")
        self.assertEqual(self.web("/api/solo/watch")[0], 401)
        self.exchange.side_effect = None
        self.exchange.return_value = {"profiles": [self.first, self.second]}
        self.assertEqual(self.web("/api/profiles")[1]["profiles"], [self.first, dict(self.second, name="第二只")])
        with self.assertRaises(tea._McpError):
            tea.preview.roster(server, 13)
        with server._db_connect() as db:
            db.execute("INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,13)")
        new = tea.preview.roster(server, 11)["members"][-1]
        self.assertNotEqual(new["id"], self.first["id"])
        self.exchange.return_value = {"profiles": [self.first, new]}
        self.assertEqual(self.web("/api/profiles")[1]["profiles"], [self.first, dict(new, name="改名后")])

    def test_no_disclosure_to_other_accounts_or_unrelated_responses(self):
        for uid in (None, 12, 13, 14):
            code, value = self.web("/api/profiles", uid)
            self.assertIn(code, (401, 403))
            self.assertEqual(set(value), {"error"})
        self.exchange.assert_not_called()
        raw = {"profile": self.first}
        self.exchange.return_value = raw
        self.assertEqual(self.web("/api/tea-social"), (200, raw))
        self.assertEqual(tea.call(server, {"id": 13, "is_ai": 1}, {"tool": "player_profiles", "args": {}}), raw)

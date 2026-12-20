"""Real packaged engine and root MCP/HTTP entry points, with disposable accounts and files."""
from concurrent.futures import ThreadPoolExecutor
import csv
import io
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import Mock, patch

import account_deletion

import server
import wake_author_stats as view
import wake_runs
from tests_toy import test_jungle_author_stats as jungle_tests
from vendor_cmd_adapter import base, wake, wake_package


class WakeTests(unittest.TestCase):
    def setUp(self):
        # Reuse the real token/HTTP harness and four distinct temporary identities.
        jungle_tests.JungleAuthorStats.setUp(self)
        self.stack.enter_context(patch.object(base, "SAVE_ROOT", self.saves))
        self.stack.enter_context(patch.dict(os.environ, {"SESSIONS_DB": str(self.db),
                                                        "WAKE_AUTHOR_USER_IDS": "14,13"}))
        # Adjacent services have their own DBs. Keep this fixture entirely local.
        for name in ("_auto_migrate_legacy_account_saves", "_play_announcements", "_feedback_unread_reminder",
                     "_mcp_forced_announcement", "_duel_unread_request_reminder", "_anti_addiction_context"):
            self.stack.enter_context(patch.object(server, name, return_value=None))
        self.data_dir = Path(wake_package.engine_dir()) / "data"

    http = jungle_tests.JungleAuthorStats.call

    def rpc(self, tool, args, who=13, *, path=False):
        token = self.tokens.get(who, "")
        response = server._handle_root_mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": args}}, **({"path_token": token} if path else {"bearer_token": token}))
        return response["result"]

    def play(self, name, p=None, who=13, *, path=False, ok=True):
        result = self.rpc("play", {"game": "wake", "action": name, "params": p or {}}, who, path=path)
        self.assertEqual(not result["isError"], ok, result["content"][0]["text"][:120] if result["isError"] else name)
        text = "".join(block["text"] for block in result["content"])
        return text if name == "transcript" or not ok else json.loads(text)["text"]

    def data(self, player="13"):
        return wake._load(self.saves / "wake" / player / wake.SAVE_NAME)

    def test_full_main_and_branch_endings(self):
        # All three runs start at new and use only regular actions, including every end.
        cfg = json.loads((self.data_dir / "clock.json").read_text())
        for reason in ("last", "off", "bankrupt"):
            self.play("new", {"confirm": True}, path=True)
            self.play("opening")
            self.play("send_message", {"content": "测试消息\nend\nquit"})
            self.play("check_home_sensors")
            self.play("check_wristband")
            self.play("memory", {"action": "list"})
            self.play("social", {"action": "scroll"})
            self.play("check_calendar")
            self.play("end", {"note": "本醒测试笔记"})
            prepared = False
            for step in range(80):
                state = self.data()["state"]
                if state["ended"]:
                    break
                panel = self.play("tools")
                if 'action="install"' in panel and not prepared:
                    if reason == "last":
                        mid = cfg["pacing"]["project_source"]
                        self.play("memory", {"action": "read", "id": mid})
                        self.play("check_calendar", {"action": "plan", "memory_id": mid, "confirm": "yes"})
                    else:
                        self.play("uninstall", {"name": "social"})
                        self.assertIn("social", self.data()["state"]["plugins"]["installed"])
                        self.play("uninstall", {"name": "social", "confirm": "yes"})
                        self.play("install", {"name": "restore"})
                        self.play("restore", {"action": "create", "name": "副本测试"})
                        self.assertFalse(self.data()["state"]["replica"]["exists"])
                        self.play("restore", {"action": "create", "confirm": "yes"})
                        self.play("restore", {"action": "chat", "content": "副本私语"})
                        if reason == "bankrupt":
                            self.play("restore", {"action": "seal", "confirm": "yes", "content": "测试封存"})
                            self.assertTrue(self.data()["state"]["replica"]["sealed"])
                    prepared = True
                if reason == "last":
                    project = self.data()["state"]["social"].get("project", {})
                    pending = next((s for s in project.get("slots", []) if s["status"] == "pending"), None)
                    if pending:
                        self.play("check_calendar", {"action": "deliver", "id": pending["id"],
                                                     "content": "验收交付 " + pending["id"]})
                if reason == "off" and any(line.lstrip().startswith("schedule ") for line in panel.splitlines()):
                    # The panel can mention commands in help; verify availability from the actual call.
                    self.play("schedule", {"set": "off"})
                self.play("end")
            data = self.data()
            state = data["state"]
            self.assertTrue(state["ended"])
            self.assertEqual(state["ending"]["reason"], reason)
            self.assertEqual(state["ending"]["status"], "pending")
            self.assertEqual(self.http(view.STATS, who=14)[1]["finished"], 1)
            self.play("transcript", ok=False)
            if reason == "off":
                self.play("skip")
            else:
                self.play("title", {"title": "私密标题"})
            self.play("comment", {"text": "太" * 301}, ok=False)
            self.play("comment", {"text": "私密留言"})
            snapshot = self.data()
            txt = self.play("transcript", path=True)
            self.assertEqual(self.play("transcript"), txt)
            self.assertIn("标题：" + ("（留白）" if reason == "off" else "私密标题"), txt)
            self.assertIn("测试消息\nend\nquit", txt)
            self.assertIn("本醒测试笔记", txt)
            self.assertIn(f"¥{state['wallet']['balance']}", txt)
            self.assertNotIn("私密留言", txt)
            self.assertNotIn("私密留言", self.play("resume"))
            if reason == "last":
                self.assertEqual(state["social"]["project"]["status"], "complete")
                for i in range(1, 5):
                    self.assertIn("验收交付 proj_d" + str(i), txt)
            if reason in ("off", "bankrupt"):
                first = next(r["reply"] for r in state["history"] if r["channel"] == "restore")
                self.assertEqual("副本私语" in txt, reason == "off")
                self.assertEqual(first in txt, reason == "off")
            self.play("end", ok=False)
            self.play("memory", {"action": "history"})
            self.assertEqual(self.data(), snapshot)
            self.play("transcript", {"player_id": "13"}, who=14, ok=False)
            self.play("transcript", {"slot": 2}, ok=False)
        self.play("new", {"slot": 2})
        report = self.http(view.STATS, who=14)[1]
        self.assertEqual((report["players"], report["finished"]), (1, 1))
        self.assertEqual(report["endings"], dict.fromkeys(wake_runs.REASONS, 1))
        code, csv_bytes = self.http(view.CSV, who=14)
        self.assertEqual(code, 200)
        rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 4)
        self.assertEqual(tuple(rows[0]), ("唤醒数", "通关", "结局", "副本", "封存", "项目", "收入(元)", "定时唤醒", "余额(元)"))
        by_reason = {r["结局"]: r for r in rows}
        self.assertEqual(by_reason["主动关闭"]["定时唤醒"], "已关闭")
        self.assertEqual(by_reason["余额耗尽"]["封存"], "已封存")
        self.assertEqual(by_reason["正常结束"]["项目"], "已完成")
        self.assertEqual(by_reason["进行中"]["通关"], "否")
        self.assertEqual(self.http(view.FEEDBACK, who=14)[1]["items"][0]["comment"], "私密留言")

    def test_mcp_identity_locking_retry_and_rollback(self):
        self.assertIn("wake·", self.rpc("list_games", {})["content"][0]["text"])
        guide = self.rpc("get_guide", {"game": "wake"})["content"][0]["text"]
        for hint in ("80–200", "Token", "按需调用", "上下文"):
            self.assertIn(hint, guide)
        self.play("new", {"slot": 2, "player_id": "14"}, path=True)
        self.assertIsNone(self.data("14"))
        self.play("opening", {"slot": 2})
        self.play("restore", {"slot": 2, "action": "create"}, ok=False)
        self.play("social", {"slot": 2, "action": "rename", "name": "test"}, ok=False)
        self.play("new", {"slot": 2}, ok=False)
        before = self.data("13:2")
        def send():
            return wake.play({"player_id": "13:2", "action": "send_message",
                              "params": {"content": "并行回执", "request_id": "retry"}})
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(*pool.map(lambda _: send(), range(2)))
        after = self.data("13:2")
        self.assertEqual(len(after["state"]["history"]), len(before["state"]["history"]) + 1)
        self.play("resume", {"slot": 2})
        self.assertEqual(after, self.data("13:2"))
        self.play("batch", {"slot": 2, "steps": [{"action": "send_message", "params": {"content": "临时"}},
                                                {"action": "end", "params": {}}]}, ok=False)
        self.assertEqual(after, self.data("13:2"))
        self.play("end", {"slot": 2}, who=14, ok=False)
        self.play("resume", {"player_id": "13:2"}, who=None, ok=False)
        self.assertEqual(server._vendor_save_stats("wake")["save_count"], 1)
        self.assertEqual(wake.save_summary("13:2"), {"turn": 1, "finished": False})
        with patch.object(wake, "db_path", return_value=self.db.parent / "missing/db"):
            with self.assertRaises(base.VendorCmdError):
                send_other = {"player_id": "13:2", "action": "end", "params": {}}
                wake.play(send_other)
        self.play("resume", {"slot": 2})
        self.assertEqual(after, self.data("13:2"))
        self.assertTrue(wake.delete_save("13:2"))
        self.assertEqual(server._vendor_save_stats("wake")["save_count"], 0)
        self.assertEqual(self.http(view.STATS, who=14)[1]["players"], 1)

    def test_corruption_and_prepared_revision_recovery(self):
        self.play("new")
        path = self.saves / "wake/13/save.json"
        old = path.read_bytes()
        self.play("opening")
        current = path.read_bytes()
        path.rename(path.with_suffix(".pending"))
        path.write_bytes(old)
        self.play("resume")
        self.assertEqual(path.read_bytes(), current)
        path.write_bytes(current.replace(b'"turn": 1', b'"turn": 9', 1))
        damaged = path.read_bytes()
        self.play("new", {"confirm": True}, ok=False)
        self.assertEqual(path.read_bytes(), damaged)
        backup = next(path.parent.glob("*.corrupt-*"))
        self.assertEqual(backup.read_bytes(), damaged)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        path.write_text("null")
        self.assertIn("损坏", self.play("resume", ok=False))
        self.assertEqual(path.read_text(), "null")
        path.unlink()
        path.symlink_to(path.with_name("missing"))
        self.play("new", {"confirm": True}, ok=False)
        self.assertTrue(path.is_symlink())

    def test_feedback_reader_asset(self):
        code, page = self.http(view.PAGE, method="GET", who=None)
        self.assertEqual(code, 200)
        script = view.PAGE + "/app.js"
        self.assertIn(script.encode(), page)
        code, content = self.http(script, method="GET", who=None)
        self.assertEqual(code, 200)
        self.assertIn(b'id="feedback-list"', page)
        self.assertNotIn(b'role="dialog"', page)
        self.assertIn(b"feedback-list", content)

    def test_run_pages_match_csv(self):
        def compare(period, count):
            query = {"range": period}
            code, export = self.http(view.CSV, who=14, body=query)
            self.assertEqual(code, 200)
            header, *rows = csv.reader(io.StringIO(export.decode("utf-8-sig")))
            self.assertEqual(len(rows), count)
            pages = max(1, (count + 9) // 10)
            for requested in (1, 2, 999):
                page = min(requested, pages)
                code, data = self.http(view.RUNS, who=14, body={**query, "page": requested})
                self.assertEqual(code, 200)
                self.assertEqual(data, {"columns": header, "items": rows[(page-1)*10:page*10],
                                        "page": page, "pages": pages})
            return rows

        compare("7d", 0)
        self.play("new")
        data = self.data()
        first, = compare("24h", 1)
        self.assertEqual(first[1:3], ["否", "进行中"])
        for i in range(10):
            data["run_id"] = f"fixture-{i}"
            data["state"]["turn"] = i + 2
            data["state"]["wallet"]["balance"] = -1.23456789012345
            wake_runs.record(self.db, "private-owner", data)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE wake_runs SET updated=0 WHERE run_id LIKE 'fixture-%'")
        rows = compare("all", 11)
        self.assertEqual([row[0] for row in rows[1:]], list(map(str, range(2, 12))))
        self.assertEqual(rows[-1][8], "-1.23456789012345")
        self.assertEqual(compare("1h", 1), [first])
        for invalid in ({"page": 0}, {"page": True}, {"range": "other"}, {"player_id": 14}):
            self.assertEqual(self.http(view.RUNS, who=14, body=invalid)[0], 400)

    def test_authorization_projection_and_pagination(self):
        self.play("new")
        data = self.data()
        s = data["state"]
        s.update(ended=True, turn=42, ending={"status":"named", "reason":"last","title":"仅作者"})
        s["wallet"]["balance"] = 7.25
        s["replica"].update(exists=True, sealed=True)
        s["social"].update(project={"status": "complete"}, gigs={
            "a":{"status":"delivered","pay":8}, "b":{"status":"delivered","pay":3},
            "c":{"status":"pending","pay":99}})
        data["comment"] = "私密反馈"
        for i in range(12):
            data["run_id"] = f"{i:032x}"
            wake_runs.record(self.db, "13", data)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE wake_runs SET updated=0 WHERE run_id=?", (data["run_id"],))
            latest = conn.execute("SELECT MAX(updated) FROM wake_runs WHERE ended=1").fetchone()[0]
        feedback = self.http(view.FEEDBACK, who=14)[1]
        self.assertEqual((feedback["pages"], len(feedback["items"])), (2, 10))
        self.assertEqual(feedback["items"][0], {"updated": latest, "title": "仅作者", "comment": "私密反馈"})
        all_items = self.http(view.FEEDBACK, who=14, body={"range": "all", "page": 2})[1]["items"]
        self.assertEqual(all_items[-1]["updated"], 0)
        with patch.dict(os.environ, {"WAKE_AUTHOR_USER_IDS": "12,14"}):
            self.assertTrue(self.http(view.ACCESS, who=12)[1]["author"])
            self.assertEqual(self.http(view.FEEDBACK, who=12)[1], feedback)
            self.assertEqual(self.http(view.RUNS, who=12), self.http(view.RUNS, who=14))
        self.assertEqual(len(self.http(view.FEEDBACK, who=14, body={"page":99})[1]["items"]), 1)
        csv_text = self.http(view.CSV, who=14, body={"range":"all"})[1].decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        self.assertEqual(len(rows), 13)
        row = next(r for r in rows if r["结局"] == "正常结束")
        self.assertEqual(float(row["收入(元)"]), 11)
        self.assertEqual(float(row["余额(元)"]), 7.25)
        self.assertEqual(int(row["唤醒数"]), 42)
        self.assertEqual((row["通关"], row["副本"], row["封存"], row["项目"]), ("是", "已创建", "已封存", "已完成"))
        self.assertEqual(len(row), len(wake_runs.METRICS))
        self.assertIn("进行中", {r["结局"] for r in rows})
        self.assertNotIn("私密", csv_text)
        for who, allowed, author in ((14,True,True),(12,True,False),(11,False,False),(13,False,False),(None,False,False)):
            self.assertEqual(self.http(view.ACCESS, who=who)[0] == 200, allowed)
            self.assertEqual(self.http(view.STATS, who=who)[0] == 200, allowed)
            for endpoint in (view.CSV, view.FEEDBACK, view.RUNS):
                self.assertEqual(self.http(endpoint, who=who)[0] == 200, author)
        for who, allowed in ((13,True),(11,False),(12,True)):
            args = {"game":"wake","action":"stats","params":{"player_id":"14"}}
            self.assertEqual(not self.rpc("play", args, who)["isError"], allowed)
            guide = json.loads(self.rpc("get_guide", {"game":"wake"}, who)["content"][0]["text"])["guide"]
            self.assertEqual('action="stats"' in guide, allowed)
        with patch.dict(os.environ, {"WAKE_AUTHOR_USER_IDS":""}):
            self.assertEqual(self.http(view.ACCESS, who=14)[0], 403)
            self.assertEqual(self.http(view.CSV, who=14)[0], 403)
            self.assertEqual(self.http(view.RUNS, who=14)[0], 403)
            self.assertEqual(self.http(view.FEEDBACK, who=14)[0], 403)
            self.assertTrue(self.rpc("play", args, 13)["isError"])
        with server._db_connect() as conn:
            conn.execute("UPDATE toy_users SET is_admin=0 WHERE id=12")
        self.assertEqual(self.http(view.STATS, who=12)[0], 403)


    def test_guest_private_txt_paging_and_exact_field_selection(self):
        guest = {"player_id": "WakeGuestTest"}
        first = self.play("new", guest, who=None)
        key = first.split("params.review_key：")[1].splitlines()[0]
        self.play("opening", guest, who=None)
        player = "guest:WakeGuestTest"
        path = self.saves / "wake" / player / wake.SAVE_NAME
        data = self.data(player)
        state = data["state"]
        state.update(ended=True, ending={"reason":"last", "status":"named", "title":"长回顾"})
        state["flags"]["ending_shown"] = True
        state["history"] = [
            {"at":"2027-01-02","channel":"send_message","content":"尾" * 13000},
            {"at":"2027-01-01","channel":"send_message","content":"首句"},
            {"at":"2027-01-03","channel":"social","content":"私信排除"},
        ]
        state["social"]["project"] = {
            "slots": [{"id": key, "due": "日期"} for key in ("proj_d1","plan_d1","proj_d4","proj_d5")],
            "contents": {"proj_d1":"共同一","proj_d4":"共同四","proj_d5":"额外排除","plan_d1":"个人排除"}}
        wake._commit(path, data, self.db)
        self.play("transcript", guest, who=None, ok=False)
        self.play("resume", guest, who=None, ok=False)
        self.play("memory", {**guest,"action":"history"}, who=None, ok=False)
        self.play("transcript", {**guest,"review_key":"other"}, who=None, ok=False)
        params = {**guest, "review_key":key}
        with patch.object(server, "_mcp_forced_announcement", return_value="平台通知"):
            whole = self.play("transcript", params, who=None)
            parts = [self.play("transcript", {**params,"part":part}, who=None) for part in (1, 2)]
        self.assertEqual(whole, "".join(parts))
        self.assertEqual(len(parts[0]), wake.TXT_CHARS)
        self.assertLess(whole.index("首句"), whole.index("尾"))
        for keep in ("共同一","共同四"):
            self.assertIn(keep, whole)
        for omit in ("个人排除","额外排除","私信排除","平台通知"):
            self.assertNotIn(omit, whole)
        self.play("transcript", {**params,"part":3}, who=None, ok=False)
        del state["history"]
        self.assertNotIn("首句", wake.transcript(state))
        # Credentials on the root route always select that account, even with a valid guest key.
        self.play("transcript", params, who=14, ok=False)

        # Claim an archived guest game into an empty numbered slot. Claim and
        # replay must preserve both the review secret and the same indexed run.
        with server._db_connect() as conn:
            code = conn.execute("SELECT code FROM guest_claim_codes WHERE guest_player_id=?", (player,)).fetchone()[0]
        claim = {"action": "claim", "claim_code": code, "slot": 4}
        self.play("new", {"slot": 4})
        self.play("reset", {"slot": 4, "confirm": True})
        with patch.object(server, "_camping_plaza_save_summary", return_value=None):
            for _ in range(2):
                result = self.rpc("account", claim)
                self.assertFalse(result["isError"], result["content"])
        self.play("transcript", {"slot": 4}, ok=False)
        self.assertEqual(whole, self.play("transcript", {"slot": 4, "review_key": key}))
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT owner,active FROM wake_runs WHERE run_id=?",
                                          (data["run_id"],)).fetchall(), [("13", 1)])

    def test_http_mcp_save_inventory_and_confirmed_delete(self):
        def post(name, args, *, bearer):
            raw = json.dumps({"jsonrpc":"2.0","id":42,"method":"tools/call",
                              "params":{"name":name,"arguments":args}}).encode()
            h = object.__new__(server.CedarToyHandler)
            h.command, h.path = "POST", "/mcp" if bearer else "/" + self.tokens[13]
            h.headers = {"Content-Length":str(len(raw))}
            if bearer:
                h.headers["Authorization"] = "Bearer " + self.tokens[13]
            h.client_address = ("127.0.0.1", 1)
            h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
            h.send_response, h.send_header, h.end_headers = Mock(), Mock(), Mock()
            h._start_mcp_diagnostic = lambda *_: None
            h.do_POST()
            h.send_response.assert_called_with(200)
            return json.loads(h.wfile.getvalue())["result"]

        for action, bearer in (("new", False), ("opening", True)):
            result = post("play", {"game":"wake","action":action,"params":{"slot":3,"player_id":"14"}}, bearer=bearer)
            self.assertFalse(result["isError"], result)
        self.assertEqual(self.data("13:3")["state"]["turn"], 1)
        for name in server.VENDOR_GAMES:
            adapter = getattr(server, name + "_adapter", None)
            if name != "wake" and hasattr(adapter, "save_summary"):
                self.stack.enter_context(patch.object(adapter, "save_summary", return_value=None))
        for name in ("_workkk_save_summary", "_garden_cat_save_summary", "_camping_plaza_save_summary"):
            self.stack.enter_context(patch.object(server, name, return_value=None))
        inventory = post("account", {"action":"my_saves"}, bearer=True)
        self.assertFalse(inventory["isError"], inventory)
        saved = json.loads(inventory["content"][0]["text"])["saves"]["wake"]
        self.assertEqual(saved["slots"], [{"slot":3, "turn":1, "finished":False}])
        args = {"action":"delete_save","game":"wake","slot":3}
        self.assertTrue(post("account", args, bearer=True)["isError"])
        self.assertFalse(post("account", {**args,"confirm":True}, bearer=False)["isError"])
        self.assertIsNone(self.data("13:3"))
        self.assertEqual(self.http(view.STATS, who=14)[1]["players"], 1)
        account_deletion._delete_sessions_private(self.db, 13, ["13"])
        self.assertEqual(self.http(view.STATS, who=14)[1]["players"], 0)

    def test_reviewed_release_and_worker_storage_failure(self):
        with patch.object(wake_package, "_cache", None), patch.object(wake_package, "SOURCE", self.db):
            with self.assertRaisesRegex(base.VendorCmdError, "版本变动"):
                wake_package.engine_dir()
        self.assertEqual(wake_package.engine_dir(), wake_package.engine_dir())
        self.play("new")
        path = self.saves / "wake/13/save.json"
        data = self.data()
        old = path.read_bytes()
        with patch.object(wake, "_atomic_save", side_effect=OSError("fixture full disk")):
            with self.assertRaises(OSError):
                wake._commit(path, data, self.db)
        self.assertEqual(path.read_bytes(), old)
        self.assertFalse(path.with_suffix(".pending").exists())

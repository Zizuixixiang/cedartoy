"""Exercise both platform transports against Workkk in-process with disposable saves."""
import asyncio
import io
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import server
from cedar_backend import workkk_postcards as cards
from tests_toy import test_account_rename
from tests_toy.test_account_saves_workkk import workkk_main


async def satellite(method, path, **kwargs):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=workkk_main.app),
                                 base_url="http://workkk.test") as client:
        return await client.request(method, path, **kwargs)


class PostcardTests(unittest.TestCase):
    def setUp(self):
        self.accounts = test_account_rename.AccountRenameTests()
        self.accounts.setUp()
        self.addCleanup(self.accounts.tearDown)
        root = Path(self.accounts.temp_dir.name)
        self.ai = self.accounts.machine_id
        self.other = self.accounts.other_machine_id
        self.human = self.accounts.human_token
        for obj, name, value in (
            (workkk_main, "_SAVE_ROOT", str(root / "saves")),
            (workkk_main, "_STATE_CACHE", {}), (workkk_main, "_STATE_WARNINGS", {}),
            (server, "SESSIONS_DB_PATH", root / "sessions.db"),
            (server, "VENDOR_SAVE_ROOT", root / "saves"),
            (server, "_auto_migrate_legacy_account_saves", Mock()),
            (server, "_anti_addiction_context", Mock(return_value=None)),
            (server, "_play_announcements", Mock(return_value="")),
        ):
            patcher = patch.object(obj, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        with server._db_connect() as conn:
            cards.init_schema(conn)
            server._init_guest_claim_table(conn)
        for player in (str(self.ai), f"{self.ai}:2", str(self.other), "guest:ct33"):
            with workkk_main._state_context(player) as state:
                state["salary_balance"] = 32

    def buy_rpc(self, params, token=None, action="shop_buy"):
        def post(url, *, json, headers, timeout):
            return asyncio.run(satellite("POST", "/mcp", json=json, headers=headers))
        with patch.object(server.httpx, "post", post):
            reply = json.loads(server._tool_play_inner(
                {"game": "workkk", "action": action, "params": params}, path_token=token))
        if "error" in reply:
            return reply
        return json.loads(reply["result"]["content"][0]["text"])

    def web(self, method, path, player, token, body=None):
        handler = object.__new__(server.CedarToyHandler)
        handler.path = f"/workkk{path}?player={player}"
        handler.command = method
        handler.client_address = ("127.0.0.1", 1)
        raw = json.dumps(body).encode() if body else b""
        handler.rfile, handler.wfile = io.BytesIO(raw), io.BytesIO()
        handler.headers = {"Cookie": f"workkk_token={token}", "Content-Length": str(len(raw)),
                           "X-Player-Id": str(self.other)}
        handler.send_response, handler.send_header, handler.end_headers = Mock(), Mock(), Mock()
        upstream = Mock()

        def forward(verb, target, body, headers):
            resp = asyncio.run(satellite(verb, target, content=body, headers=headers))
            upstream.getresponse.return_value = Mock(
                status=resp.status_code, reason=resp.reason_phrase, read=lambda: resp.content,
                getheaders=resp.headers.items, getheader=resp.headers.get)
        upstream.request.side_effect = forward
        with patch.object(server.http.client, "HTTPConnection", return_value=upstream):
            handler._handle_workkk_proxy(method)
        if path == "/postcards":
            handler.send_header.assert_any_call("Cache-Control", "private, no-store")
            upstream.request.assert_not_called()
        return handler.send_response.call_args.args[0], json.loads(handler.wfile.getvalue())

    def read(self, player):
        code, data = self.web("GET", "/postcards", player, self.human)
        self.assertEqual(code, 200)
        return data["postcards"]

    def test_confirmed_purchases_ack_refresh_and_isolation(self):
        token = self.accounts.machine_token
        params = {"item_id": "postcard", "message": "<b>你好</b>", "player_id": str(self.other)}
        receipt = self.buy_rpc(params, token)
        self.assertEqual(receipt["余额"], "$24")
        raw_call = {"name": "shop_buy", "arguments": {"item_id": "postcard", "message": params["message"]}}
        self.buy_rpc({"method": "tools/call", "params": raw_call}, token, action="rpc")
        self.buy_rpc({**params, "message": "另一只"}, self.accounts._token_for(self.other))
        slot2 = f"{self.ai}:2"
        status, web_card = self.web("POST", "/shop/buy", slot2, self.human,
                                    {"item_id": "postcard", "player_id": str(self.other)})
        self.assertEqual(status, 200)
        self.assertEqual(self.read(slot2)[0]["message"], web_card["postcard"]["message"])
        self.assertEqual(self.web("GET", "/status", slot2, self.human)[1]["pending_postcard"],
                         web_card["postcard"])
        self.web("POST", "/ack-postcard", slot2, self.human)
        self.assertIsNone(self.web("GET", "/status", slot2, self.human)[1]["pending_postcard"])
        for _ in range(2):
            history = self.read(slot2)
            self.assertEqual(len(history), 1)
            self.assertRegex(history[0]["date"], r"^\d{4}-\d\d-\d\d$")
            self.assertEqual(history[0]["stamp"], web_card["postcard"]["stamp"])
        self.assertEqual([row["message"] for row in self.read(self.ai)], ["<b>你好</b>"] * 2)
        self.assertEqual(self.web("GET", "/postcards", self.other, self.human)[0], 403)
        other_human = self.accounts._token_for(self.accounts.other_human_id)
        with server._db_connect() as conn:
            conn.execute("INSERT INTO user_bindings (human_user_id, ai_user_id) VALUES (?, ?)",
                         (self.accounts.other_human_id, self.other))
        other_history = self.web("GET", "/postcards", self.other, other_human)[1]["postcards"]
        self.assertEqual([row["message"] for row in other_history], ["另一只"])
        for token, code in [("", 401), (self.accounts.machine_token, 403),
                            (self.accounts._token_for(self.accounts.other_human_id), 403)]:
            self.assertEqual(self.web("GET", "/postcards", self.ai, token)[0], code)
        for invalid in [f"{self.ai}:0", f"{self.ai}:1", f"{self.ai}:6", "guest:test", f"{self.ai}:02"]:
            self.assertEqual(self.web("GET", "/postcards", invalid, self.human)[0], 400)

    def test_failed_ordinary_and_untrusted_purchases(self):
        params = {"item_id": "postcard"}
        token = self.accounts.machine_token
        for item in ("coffee", "milk_tea"):
            self.buy_rpc({"item_id": item}, token)
            self.web("POST", "/shop/buy", self.ai, self.human, {"item_id": item})
        with workkk_main._state_context(str(self.ai)) as state:
            state["salary_balance"] = 0
        self.assertIn("error", self.buy_rpc(params, token))
        self.assertIn("error", self.web("POST", "/shop/buy", self.ai, self.human, params)[1])
        self.assertIn("postcard", self.buy_rpc({**params, "player_id": "ct33"}))
        with workkk_main._state_context(str(self.accounts.human_id)) as state:
            state["salary_balance"] = 8
        self.assertIn("postcard", self.buy_rpc(params, self.human))
        with server._db_connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM workkk_postcards").fetchone()[0], 0)
        self.assertEqual(self.read(self.ai), [])
        self.assertEqual(self.read(f"{self.ai}:2"), [])

    def test_invalid_receipts_never_create_history(self):
        request = {"method": "tools/call", "id": 7, "params": {
            "name": "shop_buy", "arguments": {"item_id": "postcard"}}}
        paid = {"购买": "✉️明信片", "postcard": {"message": "信", "stamp": "🌸"}}
        text = {"type": "text", "text": json.dumps(paid)}
        reply = {"jsonrpc": "2.0", "id": 7, "result": {"content": [text]}}
        for invalid in (
            {**reply, "error": {"code": -32000}}, {**reply, "id": 8},
            {**reply, "result": {"isError": True, "content": [text]}},
            {**reply, "result": {"content": [{**text, "text": "invalid"}]}},
        ):
            cards.record_rpc_purchase(server._db_connect, (self.ai, 1), request, invalid)
        for invalid in ({**paid, "error": "余额不足"}, {**paid, "postcard": {}},
                        {"pending_postcard": paid["postcard"]}, {**paid, "postcard": {"message": " "}}):
            cards.record_purchase(server._db_connect, (self.ai, 1), invalid)
        self.assertEqual(self.read(self.ai), [])

    def test_archive_failure_keeps_paid_receipt_and_never_resubmits(self):
        with server._db_connect() as conn:
            conn.execute("DROP TABLE workkk_postcards")
        with self.assertLogs(cards.logger, level="ERROR"):
            for index, receipt in enumerate((
                self.buy_rpc({"item_id": "postcard"}, self.accounts.machine_token),
                self.web("POST", "/shop/buy", self.ai, self.human, {"item_id": "postcard"})[1],
            )):
                self.assertEqual(receipt["平台回看提示"], cards.COPY_WARNING)
                self.assertEqual(receipt["余额"], ("$24", "$16")[index])
                self.assertIn("postcard", receipt)

    def test_retention_and_machine_deletion(self):
        receipt = {"购买": "✉️明信片", "postcard": {"message": "一", "stamp": "🌸"}}
        cards.record_purchase(server._db_connect, (self.ai, 2), receipt)
        with patch.object(cards, "KEEP_PER_SLOT", 2):
            for text in "甲乙丙":
                receipt["postcard"]["message"] = text
                cards.record_purchase(server._db_connect, (self.other, 1), receipt)
        self.assertEqual([r["message"] for r in cards.list_cards(server._db_connect, (self.other, 1))],
                         ["丙", "乙"])
        with server._db_connect() as conn:
            conn.execute("DELETE FROM toy_users WHERE id=?", (self.other,))
        self.assertEqual(cards.list_cards(server._db_connect, (self.other, 1)), [])
        self.assertEqual(len(self.read(f"{self.ai}:2")), 1)

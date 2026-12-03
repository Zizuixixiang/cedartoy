import http.client
import io
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

import detroit_extras as reader


HOST = "detroit-extras-preview-20261116.d7kjvtpfc4.chatgpt.site"
PATH = "/integrations/4399/reader"
TOKEN = "dummy-reader-credential"
SESSION = "test-session"
LOCALE = {"locale": "zh-Hant"}
INIT = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
        "serverInfo": {"name": "detroit-story-hut", "version": "1.0.0"}}
RESULT = {
    "content": [{"type": "text", "text": "原文\n第二段\u2028引用"},
                {"type": "resource", "resource": {"uri": "story://source/2", "text": "作者引文"}}],
    "structuredContent": {"next_page": 7, "version": "2026/冬", "sources": ["story://source/2"]},
    "_meta": {"author_reference": "ref-2"},
}


def wire(status=200, body=b"", media="application/json", **headers):
    # Exercise the stdlib HTTP response reader without opening a socket.
    fields = {"Content-Type": media, "Content-Length": str(len(body)), **headers}
    head = "\r\n".join([f"HTTP/1.1 {status} fixture", *(f"{k}: {v}" for k, v in fields.items()), "", ""])
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(head.encode("ascii") + body)
    response = http.client.HTTPResponse(sock)
    response.begin()
    return response


def rpc(result, request_id=2, **headers):
    msg = {"jsonrpc": "2.0", "id": request_id, "result": result}
    return wire(body=json.dumps(msg, ensure_ascii=False).encode(), **headers)


class ReaderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.key = Path(temp.name) / "test.key"
        self.key.write_text(TOKEN + "\n", encoding="ascii")
        key_patch = patch.object(reader, "KEY_FILE", self.key)
        key_patch.start()
        self.addCleanup(key_patch.stop)
        # Every possible connection must be explicitly scripted by the test.
        net_patch = patch.object(reader.http.client, "HTTPSConnection", side_effect=AssertionError("unexpected I/O"))
        self.connect = net_patch.start()
        self.addCleanup(net_patch.stop)

    @contextmanager
    def upstream(self, *responses):
        replies = iter(responses)
        seen = []

        def connection(host, timeout):
            self.assertEqual(host, HOST)
            self.assertTrue(0 < timeout <= reader.IO_TIMEOUT)
            response = next(replies)
            conn = Mock()

            def request(method, path, body=None, headers=None):
                self.assertEqual(path, PATH)
                self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
                self.assertEqual(headers["Accept"], "application/json, text/event-stream")
                self.assertEqual(headers["Accept-Encoding"], "identity")
                self.assertFalse(set(map(str.lower, headers)) & {"cookie", "origin", "referer", "x-player-id"})
                seen.append((method, dict(headers), json.loads(body) if body else None))

            conn.request.side_effect = request
            if isinstance(response, Exception):
                conn.getresponse.side_effect = response
            else:
                conn.getresponse.return_value = response
            return conn

        self.connect.side_effect = connection
        yield seen
        self.assertIsNone(next(replies, None), "scripted response was not consumed")

    def test_four_exact_calls_stateful_and_stateless(self):
        for action, args, session in (
            ("list_original_afterstories", {"locale": "zh-Hans"}, SESSION),
            ("read_original_afterstory", {**LOCALE, "story_id": "part_02", "page": 100, "version": "冬" * 100}, SESSION),
            ("read_original_afterstory", {**LOCALE, "story_id": "a" * 100}, None),
            ("list_production_talks", LOCALE, None),
            ("read_production_talk", {**LOCALE, "id": "interview_1"}, SESSION),
        ):
            headers = {"Set-Cookie": "sid=private"}
            responses = [wire(202), rpc(RESULT)]
            if session:
                headers["Mcp-Session-Id"] = session
                responses.append(wire(405))
            with self.subTest(action=action), self.upstream(rpc(INIT, 1, **headers), *responses) as seen:
                self.assertEqual(reader.read(action, args), RESULT)
                self.assertEqual([r[0] for r in seen], ["POST"] * 3 + (["DELETE"] if session else []))
                self.assertEqual(seen[0][2], {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                              "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                                         "clientInfo": {"name": "CedarToy", "version": "1.0"}}})
                self.assertNotIn("Mcp-Session-Id", seen[0][1])
                for _, hdrs, _ in seen[1:]:
                    self.assertEqual(hdrs.get("Mcp-Session-Id"), session)
                    self.assertEqual(hdrs["MCP-Protocol-Version"], INIT["protocolVersion"])
                self.assertEqual(seen[1][2], {"jsonrpc": "2.0", "method": "notifications/initialized"})
                self.assertEqual(seen[2][2], {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                              "params": {"name": action, "arguments": args}})

    def test_sse_multiline_notifications_correlation_and_no_wait_for_eof(self):
        notify = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}
        answer = {"jsonrpc": "2.0", "id": 2, "result": RESULT}
        event = json.dumps([notify, answer], ensure_ascii=False, indent=1)
        body = ("\ufeff: heartbeat\r\nevent: message\r\ndata: " + json.dumps(notify)
                + '\r\n\r\ndata: {"jsonrpc":"2.0","id":9,"result":{}}\r\n\r\n'
                + "\r\n".join("data: " + line for line in event.split("\n")) + "\r\n\r\n").encode()
        response = wire(body=body, media="text/event-stream; charset=utf-8")
        # Split UTF-8, BOM and CRLF. The server keeps the stream open.
        response.read1 = Mock(side_effect=[*(bytes([byte]) for byte in body), AssertionError("read after result")])
        init_event = "data: " + json.dumps({"jsonrpc": "2.0", "id": 1, "result": INIT}) + "\n\n"
        with self.upstream(wire(body=init_event.encode(), media="text/event-stream"), wire(202), response):
            self.assertEqual(reader.read("read_production_talk", {**LOCALE, "id": "entry"}), RESULT)

    def test_whitelist_and_argument_contract_rejected_before_key_or_network(self):
        invalid = [
            ("list_extras", LOCALE), ("read_extra", LOCALE), ("create_save", LOCALE), ("tools/list", LOCALE),
            ("list_original_afterstories", {}), ("list_original_afterstories", {"locale": "en"}),
            ("list_original_afterstories", {**LOCALE, "page": 1}), ("read_original_afterstory", LOCALE),
            ("read_production_talk", LOCALE), ("list_production_talks", {"locale": []}),
        ]
        for key in ("url", "player_id", "token", "cookie", "action", "slot", "confirm_spoiler"):
            invalid.append(("list_production_talks", {**LOCALE, key: "bad"}))
        for field, values in {
            "page": [0, 101, True, 1.0, "2", None], "version": [None, 1, "版" * 101],
            "story_id": ["", "a" * 101, "A", "a\n", "a/b", "词", None],
        }.items():
            invalid.extend(("read_original_afterstory", {**LOCALE, "story_id": "ok", field: v}) for v in values)
        for key, v in (("id", "A"), ("id", "a" * 101), ("page", 1), ("version", ""), ("story_id", "ok")):
            invalid.append(("read_production_talk", {**LOCALE, "id": "ok", key: v}))
        with patch.object(reader, "_bearer", side_effect=AssertionError("read key")):
            for action, args in invalid:
                with self.subTest(action=action, args=args), self.assertRaises(reader.ExtrasError):
                    reader.read(action, args)
        self.connect.assert_not_called()

    def test_key_and_http_errors_do_not_disclose_credentials_or_follow_redirects(self):
        for content in (b"", b"bad\r\nCookie: private", b"x" * 8193, b"\xf0"):
            self.key.write_bytes(content)
            with self.assertRaisesRegex(reader.UpstreamError, "^故事小屋服务凭据不可用。$"):
                reader.read("list_production_talks", LOCALE)
        self.key.unlink()
        with self.assertRaisesRegex(reader.UpstreamError, "^故事小屋服务凭据不可用。$"):
            reader.read("list_production_talks", LOCALE)
        self.connect.assert_not_called()
        self.key.write_text(TOKEN)
        for status in (301, 307, 401, 403, 500):
            with self.subTest(status=status), self.upstream(wire(status, TOKEN.encode(), Location="https://example.org")):
                with self.assertRaisesRegex(reader.UpstreamError, f"^故事小屋服务返回 HTTP {status}。$"):
                    reader.read("list_production_talks", LOCALE)
        for exception in (TimeoutError(TOKEN), OSError(TOKEN), http.client.HTTPException(TOKEN)):
            with self.upstream(exception), self.assertRaises(reader.UpstreamError) as caught:
                reader.read("list_production_talks", LOCALE)
            self.assertNotIn(TOKEN, str(caught.exception))

    def test_negotiation_and_notification_errors_stop_before_tool_call(self):
        for init, hdrs, message in (
            ({**INIT, "protocolVersion": "unknown"}, {}, "协议版本"),
            ({**INIT, "capabilities": {}}, {}, "工具能力"),
            (INIT, {"Mcp-Session-Id": "invalid session"}, "会话头"),
        ):
            with self.upstream(rpc(init, 1, **hdrs)), self.assertRaisesRegex(reader.UpstreamError, message):
                reader.read("list_production_talks", LOCALE)
        with self.upstream(rpc(INIT, 1), wire(401)), self.assertRaisesRegex(reader.UpstreamError, "401"):
            reader.read("list_production_talks", LOCALE)

    def test_session_404_reinitializes_only_once_and_cleanup_is_best_effort(self):
        def session_start(id_):
            return rpc(INIT, 1, **{"Mcp-Session-Id": id_})
        with self.upstream(session_start("old"), wire(202), wire(404), session_start("new"), wire(202),
                           rpc(RESULT), OSError("cleanup failed")) as seen:
            self.assertEqual(reader.read("list_production_talks", LOCALE), RESULT)
            self.assertEqual([hdr.get("Mcp-Session-Id") for _, hdr, _ in seen],
                             [None, "old", "old", None, "new", "new", "new"])
        with self.upstream(session_start("old"), wire(404), session_start("new"), wire(404)):
            with self.assertRaisesRegex(reader.UpstreamError, "会话已过期"):
                reader.read("list_production_talks", LOCALE)

    def test_tool_result_errors_and_private_upstream_diagnostics(self):
        author_error = {"isError": True, "content": [{"type": "text", "text": "请重新选择版本。"}]}
        with self.upstream(rpc(INIT, 1), wire(202), rpc(author_error)):
            self.assertEqual(reader.read("list_production_talks", LOCALE), author_error)
        responses = [
            rpc(RESULT, 3), rpc({"content": "bad"}), rpc({"content": [], "isError": 1}),
            rpc({**author_error, "_meta": {"secret": TOKEN}}), rpc({"content": [{"type": "text", "text": TOKEN}]}),
            wire(body=json.dumps({"jsonrpc": "2.0", "id": 2, "error": {"message": TOKEN}}).encode()),
            wire(body=b"bad json"), wire(body=b"\xff"), wire(body=b"{}", media="text/html"),
            wire(body=b"{}", **{"Content-Encoding": "gzip"}),
            rpc(RESULT, **{"Content-Length": "9999"}),
        ]
        for response in responses:
            with (self.upstream(rpc(INIT, 1), wire(202), response), self.assertNoLogs(level="DEBUG"),
                  self.assertRaises(reader.UpstreamError) as caught):
                reader.read("list_production_talks", LOCALE)
            self.assertNotIn(TOKEN, str(caught.exception))

    def test_response_limits_apply_to_json_sse_comments_and_deadline(self):
        for media in ("application/json", "text/event-stream"):
            with patch.object(reader, "MAX_BYTES", 512), self.upstream(
                rpc(INIT, 1), wire(202), wire(body=b":" + b"x" * 512, media=media),
            ), self.assertRaisesRegex(reader.UpstreamError, "大小"):
                reader.read("list_production_talks", LOCALE)
        with patch.object(reader.time, "monotonic", side_effect=[0, 0, reader.CALL_TIMEOUT + 1]):
            with self.upstream(rpc(INIT, 1)), self.assertRaisesRegex(reader.UpstreamError, "超时"):
                reader.read("list_production_talks", LOCALE)

"""Shared human-only, no-store transport for standalone author views."""
import json
from pathlib import Path
import sqlite3
from .errors import _McpError

ROOT = Path(__file__).resolve().parent.parent
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
CSP = "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


def serve(handler, server, *, game, assets, endpoints, handle):
    post = handler.command == "POST"
    if post:
        # A rejected request may still have unread bytes on an HTTP/1.1 connection.
        handler.close_connection = True

    def reply(payload, status=200):
        headers = {**HEADERS, **({"Connection": "close"} if post else {})}
        return handler._send_json(payload, status=status, extra_headers=headers)

    path = handler.path
    if handler.command == "GET" and path in assets:
        filename, media = assets[path]
        data = (ROOT / filename).read_bytes()
        handler.send_response(200)
        handler.send_header("Content-Type", media + "; charset=utf-8")
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Content-Security-Policy", CSP)
        for key, value in HEADERS.items():
            handler.send_header(key, value)
        handler.end_headers()
        handler.wfile.write(data)
        return
    if not post or path not in endpoints:
        return reply({"error": "找不到页面"}, 404)
    if handler.headers.get("Origin") is not None and not handler._tarot_origin_allowed():
        return reply({"error": "请求来源不符"}, 403)
    if handler.headers.get_content_type() != "application/json":
        return reply({"error": "需要 JSON 请求"}, 415)
    lengths = handler.headers.get_all("Content-Length", [])
    if handler.headers.get("Transfer-Encoding") is not None or len(lengths) != 1:
        return reply({"error": "请求长度无效"}, 400)
    length = lengths[0]
    if not length.isascii() or not length.isdecimal() or len(length) > 4 or not 0 < int(length) <= 1024:
        return reply({"error": "请求长度无效"}, 413)

    try:
        user = server._require_human_account(server._extract_bearer(handler.headers))
        allowed = server._can_view_game_stats(game, user["id"])
    except _McpError as exc:
        if exc.code == -32001:
            return reply({"error": "请先在 4399 登录人类账号"}, 401)
        return reply({"error": "当前账号无权查看本游戏统计"}, 403)
    except sqlite3.Error:
        return reply({"error": "暂时无法验证账号"}, 503)
    if not allowed:
        return reply({"error": "当前账号无权查看本游戏统计"}, 403)

    raw = handler.rfile.read(int(length))
    if len(raw) != int(length):
        return reply({"error": "请求内容不完整"}, 400)
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return reply({"error": "请求格式无效"}, 400)
    if not isinstance(body, dict):
        return reply({"error": "需要 JSON 对象"}, 400)
    return handle(handler, server, user, path, body, reply)

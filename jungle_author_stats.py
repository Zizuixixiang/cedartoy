"""Read-only Jungle author view and aggregate report."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from time import time

import jungle_analytics
from jungle_analytics import WINDOWS
from admin_dashboard import _read_only_connect
from cedar_backend.errors import _McpError

# Keep this one server-side key aligned with the game adapter and homepage.
GAME_ID = "jungle"
PAGE = "/jungle/author-stats"
ACCESS = PAGE + "/access"
STATS = PAGE + "/stats"
ROOT = Path(__file__).resolve().parent
ASSETS = {
    PAGE: ("jungle_author_stats.html", "text/html"),
    PAGE + "/app.js": ("jungle_author_stats.js", "text/javascript"),
}
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
CSP = "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


def handles(path):
    bare = path.partition("?")[0]
    return bare in ASSETS or bare in (ACCESS, STATS)


def _activity(path, period, now):
    start = now - WINDOWS[period]
    with closing(_read_only_connect(path)) as conn:
        table = conn.execute("SELECT type FROM sqlite_master WHERE name = 'game_activity_events'").fetchone()
        if table and table["type"] != "table":
            raise sqlite3.DatabaseError("Invalid activity table")
        row = conn.execute("""
            SELECT COUNT(DISTINCT CASE WHEN identity_type='ai' THEN identity_id END) AS ai_users,
                   COUNT(*) AS operations
            FROM game_activity_events
            WHERE game = ? AND occurred_at >= ? AND occurred_at < ?
              AND identity_type IN ('ai', 'human')
        """, (GAME_ID, start, now)).fetchone() if table else None
    return {
        "range": period,
        "generated_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "ai_users": row["ai_users"] if row else 0, "operations": row["operations"] if row else 0,
    }


def report(server, period):
    now = time()
    result = _activity(server.SESSIONS_DB_PATH, period, now)
    result["lifecycle"] = jungle_analytics.aggregate(server.SESSIONS_DB_PATH, period, now=now)
    try:
        count = server._vendor_save_stats(GAME_ID)["save_count"]
    except OSError:
        count = None
    result["current_saves"] = count if type(count) is int and count >= 0 else None
    return result


def serve(handler, server):
    post = handler.command == "POST"
    if post:
        # A rejected request may still have unread bytes on an HTTP/1.1 connection.
        handler.close_connection = True

    def reply(payload, status=200):
        headers = {**HEADERS, **({"Connection": "close"} if post else {})}
        return handler._send_json(payload, status=status, extra_headers=headers)

    path = handler.path
    if handler.command == "GET" and path in ASSETS:
        filename, media = ASSETS[path]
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
    if not post or path not in (ACCESS, STATS):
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
        allowed = server._can_view_game_stats(GAME_ID, user["id"])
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
    if path == ACCESS:
        if body:
            return reply({"error": "权限查询无需参数"}, 400)
        return reply({"allowed": True})
    period = body.get("range", "7d")
    if body.keys() - {"range"} or not isinstance(period, str) or period not in WINDOWS:
        return reply({"error": "统计参数无效"}, 400)
    try:
        return reply(report(server, period))
    except (sqlite3.Error, OSError):
        return reply({"error": "暂时无法读取统计"}, 503)

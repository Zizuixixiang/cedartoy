"""Read-only Jungle author view and aggregate report."""
from contextlib import closing
from datetime import datetime, timezone
import sqlite3
from time import time

import jungle_analytics
from jungle_analytics import WINDOWS
from admin_dashboard import _read_only_connect
from cedar_backend import author_stats_http

# Keep this one server-side key aligned with the game adapter and homepage.
GAME_ID = "jungle"
PAGE = "/jungle/author-stats"
ACCESS = PAGE + "/access"
STATS = PAGE + "/stats"
ASSETS = {
    PAGE: ("jungle_author_stats.html", "text/html"),
    PAGE + "/app.js": ("jungle_author_stats.js", "text/javascript"),
}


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
    return author_stats_http.serve(handler, server, game=GAME_ID, assets=ASSETS,
                                   endpoints=(ACCESS, STATS), handle=_api)


def _api(handler, server, user, path, body, reply):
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

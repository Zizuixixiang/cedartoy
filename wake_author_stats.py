"""Human author dashboard. Aggregate authorization never grants access to individual runs."""
import os
import sqlite3

from cedar_backend import author_stats_http
import wake_runs

WINDOWS = wake_runs.WINDOWS
PAGE = "/wake/author-stats"
ASSETS = {PAGE: ("wake_author_stats.html", "text/html"),
          PAGE + "/app.js": ("wake_author_stats.js", "text/javascript")}
ACCESS, STATS, FEEDBACK, CSV, RUNS = (PAGE + "/" + key for key in ("access", "stats", "feedback", "csv", "runs"))
ENDPOINTS = (ACCESS, STATS, FEEDBACK, CSV, RUNS)


def handles(path):
    bare = path.partition("?")[0]
    return bare in ASSETS or bare in ENDPOINTS


def current_save_count(db):
    try:
        return wake_runs.read(db, wake_runs.save_count)
    except (OSError, sqlite3.Error):
        return None


def report(server, period):
    return wake_runs.read(server.SESSIONS_DB_PATH, wake_runs.report, period)


def _api(handler, server, user, path, body, reply):
    # Shared transport has already reauthenticated the human and checked the current account grant.
    author = str(user["id"]) in {s.strip() for s in os.getenv("WAKE_AUTHOR_USER_IDS", "").split(",")}
    if path == ACCESS:
        return reply({"allowed": True, "author": author}) if not body else reply({"error": "权限查询无需参数"}, 400)
    if path in (FEEDBACK, CSV, RUNS) and not author:
        return reply({"error": "仅本作已授权的人类作者可读取逐局数据"}, 403)
    period, page = body.get("range", "7d"), body.get("page", 1)
    if (body.keys() - ({"range", "page"} if path in (FEEDBACK, RUNS) else {"range"})
            or not isinstance(period, str) or period not in wake_runs.WINDOWS
            or type(page) is not int or page < 1):
        return reply({"error": "统计参数无效"}, 400)
    try:
        if path == STATS:
            return reply(report(server, period))
        if path == FEEDBACK:
            return reply(wake_runs.read(server.SESSIONS_DB_PATH, wake_runs.feedback, period, page))
        if path == RUNS:
            return reply(wake_runs.read(server.SESSIONS_DB_PATH, wake_runs.run_page, period, page))
        data = wake_runs.read(server.SESSIONS_DB_PATH, wake_runs.export_csv, period).encode("utf-8-sig")
    except (OSError, sqlite3.Error):
        return reply({"error": "暂时无法读取统计"}, 503)
    handler.send_response(200)
    for key, value in author_stats_http.HEADERS.items():
        handler.send_header(key, value)
    handler.send_header("Connection", "close")
    handler.send_header("Content-Disposition", 'attachment; filename="wake-runs.csv"')
    handler.send_header("Content-Type", "text/csv; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def serve(handler, server):
    return author_stats_http.serve(handler, server, game="wake", assets=ASSETS,
                                  endpoints=ENDPOINTS, handle=_api)

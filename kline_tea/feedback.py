"""Account-scoped guestbook. No access to platform tickets or family saves."""
from contextlib import closing
import os
import re
import sqlite3
import time

from cedar_backend.errors import _McpError
from . import GAME, actor_key, exchange, require_enabled, preview
from .stats import report_db, since, WINDOWS


def grants(server, user):
    uid = user["id"]
    if preview.selected():
        _, handle = preview.moderation(server, uid)
        return True, handle
    with closing(server._read_only_connect(server.TURTLE_DB_PATH)) as db:
        row = db.execute("SELECT is_admin FROM toy_users WHERE id=? AND is_ai=? AND deleted_at IS NULL",
                         (uid, int(user["is_ai"]))).fetchone()
    if not row:
        raise _McpError(-32001, "账号不可用")
    # Never upgrade the old read-only list or a statistics grant to write access.
    authors = os.getenv("KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS", "").split(",")
    handle = str(uid) in {x.strip() for x in authors}
    return bool(row[0] == 1 or handle), handle


def access(server, user):
    stats = server._can_view_game_stats(GAME, user["id"])
    view, handle = grants(server, user)
    if not (stats or view):
        raise _McpError(-32003, "无管理权限")
    return dict(allowed=True, stats=stats, feedback=view, handle=handle)


def listing(db, params, owner=None, manage=False):
    page, period = params.get("page", 1), params.get("range", "all")
    status = params.get("status", "all")
    allowed = {"page", "range"} if owner is not None else {"page", "range", "status"}
    if status not in ("all", "pending", "replied", "closed"):
        raise _McpError(-32602, "意见状态无效")
    if (params.keys() - allowed or type(page) is not int or page < 1
            or not isinstance(period, str) or period not in WINDOWS):
        raise _McpError(-32602, "意见簿分页或时段无效")
    now = int(time.time())
    where = "submitted BETWEEN ? AND ?"
    args = [since(period, now), now]
    if owner is not None:
        where += " AND owner=?"
        args.append(owner)
    if status == "closed":
        where += " AND closed IS NOT NULL"
    elif status in ("pending", "replied"):
        exists = "EXISTS" if status == "replied" else "NOT EXISTS"
        where += f""" AND closed IS NULL AND {exists} (
            SELECT 1 FROM feedback_actions a WHERE a.ref=feedback.ref AND a.body IS NOT NULL)"""
    total = db.execute("SELECT count(*) FROM feedback WHERE " + where, args).fetchone()[0]
    pages = max(1, (total+9)//10)
    page = min(page, pages)
    items = []
    for ref, submitted, body, rev, closed, known in db.execute(f"""
            SELECT ref,submitted,body,revision,closed,owner IS NOT NULL FROM feedback
            WHERE {where} ORDER BY submitted DESC,rowid DESC LIMIT 10 OFFSET ?""", (*args, (page-1)*10)):
        replies = [dict(sent=t, body=text) for t, text in db.execute("""
            SELECT sent,body FROM feedback_actions WHERE ref=? AND body IS NOT NULL ORDER BY revision""", (ref,))]
        item = dict(updated=submitted, body=body, replies=replies, closed=closed,
                    status="已结单" if closed is not None else "已回复" if replies else "待回复")
        if manage and closed is None:
            item.update(ref=ref, revision=rev, can_reply=bool(known))
        items.append(item)
    return dict(items=items, page=page, pages=pages)


def _actor(server, user):
    if preview.selected():
        return preview.roster(server, user["id"])["actor"]
    return actor_key(user["id"])


def execute(server, user, action, params):
    require_enabled()
    try:
        if action == "my_feedback":
            owner = _actor(server, user)
            with report_db(server) as db:
                result = listing(db, params, owner)
            if preview.selected() and owner != _actor(server, user):
                raise preview.denied()
            return result
        view, handle = grants(server, user)
        if not view:
            raise _McpError(-32003, "无意见簿权限")
        if action == "feedback":
            with report_db(server) as db:
                result = listing(db, params, manage=handle)
            if preview.selected() and (view, handle) != grants(server, user):
                raise preview.denied()
            return result
        if not handle:
            raise _McpError(-32003, "无意见处理权限")
        fields = {"ref", "revision", "client_id"}
        if action == "feedback_reply":
            fields.add("body")
        if (action not in ("feedback_reply", "feedback_close") or params.keys() != fields
                or not isinstance(params["ref"], str) or not re.fullmatch("[a-f0-9]{32}", params["ref"])
                or type(params["revision"]) is not int or not 0 <= params["revision"] < 2**53
                or not isinstance(params["client_id"], str)
                or not re.fullmatch("[a-zA-Z0-9_-]{1,64}", params["client_id"])):
            raise _McpError(-32602, "请使用当前意见的编号、版本和本次唯一请求编号")
        mutation = dict(params, actor=_actor(server, user), action=action.removeprefix("feedback_"))
        if "body" in mutation:
            text = mutation["body"]
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 600 or "\0" in text:
                raise _McpError(-32602, "回复须为 1 至 600 字")
            mutation["body"] = text.strip()
        return exchange("/feedback", server=server, authenticated_id=user["id"], mutation=mutation)
    except (sqlite3.Error, OSError):
        raise _McpError(-32603, "意见簿暂不可用") from None

"""Cedar-owned gateway. Only this process sees CedarToy credentials."""
from contextlib import closing
import base64
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import socket
import sqlite3
import uuid

import httpx

from cedar_backend.errors import _McpError
from shared_craft_adapter.client import ContentResult
from .prepare import APPROVED, REVIEW
from . import preview

ROOT = Path(__file__).parent
GAME = "kline_tea"
TITLE = "K线茶话会"
PAGE = "/kline-tea/"
TOOLS = ("player_profiles", "game_start", "game_state", "game_move", "game_wait",
         "game_chat", "game_mark", "game_review", "tea_scene")


def enabled():
    mode = os.getenv("KLINE_TEA_MODE")
    if preview.selected():
        return preview.config() is not None
    if not os.getenv("KLINE_TEA_RUNTIME", "").startswith("/"):
        return False
    if mode == "review":
        try:
            return all(name == "lo" for _, name in socket.if_nameindex())
        except OSError:
            return False
    return bool(mode == "production" and APPROVED)


def require_enabled():
    if not enabled():
        raise preview.denied()


def production():
    return os.getenv("KLINE_TEA_MODE") == "production" and enabled()


def runtime():
    if preview.selected():
        return preview.RUNTIME, "review"
    return Path(os.environ["KLINE_TEA_RUNTIME"]), os.environ["KLINE_TEA_MODE"]


def card(metric="--"):
    icon = base64.b64encode((ROOT / "icon.svg").read_bytes()).decode()
    return dict(id=GAME, category="mini", watch=True, name=TITLE, favoritable=True,
                iconData="data:image/svg+xml;base64," + icon,
                mission="MISSION: BLIND K", location="LOCATION: TEA ROOM",
                glyph="茶", badge="K LINE", level="LV.01", metricLabel="存档数", metric=metric,
                short="历史盲 K · 模拟交易",
                desc="隐去股票和 ETF 的名字，逐日揭开走势。自己试一局，围观小机，或坐在同一张茶桌旁各自做决定。",
                logs=["模拟交易，不涉及真实资金。",
                      "可独玩、围观小机或双人对局。", "作者：西宁、徵远 · 小红书号 3814222800"],
                stats=[], footerIcons=["茶", "K", "◇"], tags=["模拟", "双人", "MCP"], ranks=[],
                url=PAGE, watchLabel="进入茶话会 →")


def actor_key(uid):
    return hashlib.sha256(f"kline:actor:{uid}".encode()).hexdigest()


def identity(server, account):
    if preview.selected():
        return preview.roster(server, account["id"])
    uid = int(account["id"])
    ai = bool(account["is_ai"])
    with closing(server._read_only_connect(server.TURTLE_DB_PATH)) as conn:
        conn.execute("BEGIN")
        person = conn.execute("SELECT username FROM toy_users WHERE id=? AND is_ai=? AND deleted_at IS NULL",
                              (uid, ai)).fetchone()
        if not person:
            raise _McpError(-32001, "账号不可用")
        owners = conn.execute("""
            SELECT u.id,u.username FROM user_bindings b JOIN toy_users u ON u.id=b.human_user_id
            WHERE b.ai_user_id=? AND u.is_ai=0 AND u.deleted_at IS NULL""", (uid,)).fetchall() if ai else []
        if len(owners) > 1:
            raise _McpError(-32001, "存在多个有效绑定，无法确定家庭")
        solo = ai and not owners
        owner, name = owners[0] if owners else (uid, person[0])
        family = hashlib.sha256(f"kline:{'solo' if solo else 'home'}:{owner}".encode()).hexdigest()
        members = [(uid, person[0], "solo")] if solo else conn.execute("""
            SELECT a.id,a.username,b.rowid || ':' || coalesce(b.created_at, '')
            FROM user_bindings b JOIN toy_users a ON a.id=b.ai_user_id
            WHERE b.human_user_id=? AND a.is_ai=1 AND a.deleted_at IS NULL ORDER BY a.id""", (owner,)).fetchall()
    profiles = []
    active = None
    for member, label, binding in members:
        pid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{family}/{member}/{binding}"))
        profiles.append({"id": pid, "name": label[:20]})
        if ai and member == uid:
            active = pid
    if ai and not active:
        raise _McpError(-32001, "绑定已变化")
    return dict(family=family, role="ai" if ai else "human", solo=solo, profile=active,
                actor=actor_key(uid),
                members=profiles, human="玩家" if solo else name[:20])


def call(server, account, request, *, timeout=38):
    require_enabled()
    who = identity(server, account)
    # Only game parameters cross the UDS. Reject accidental embedded login fields too.
    blocked_fields = {"authorization", "password", "token", "access_token", "bearer_token",
                      "path_token", "player_id", "family_id", "user_id"}
    if preview.selected():
        blocked_fields.update({"username", "identity", "actor", "family", "human_user_id",
                               "ai_user_id", "is_admin", "is_ai", "cookie", "credentials",
                               "preview_feedback_write", "handle", "is_author"})
    stack = [request]
    if isinstance(request.get("path"), str):
        stack.append(parse_qs(urlsplit(request["path"]).query, keep_blank_values=True))
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if any(k.lower() in blocked_fields for k in item):
                raise _McpError(-32602, "请勿传入平台身份或凭据")
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    result = exchange("/play", identity=who, request=request, timeout=timeout)
    # Long waits may outlive a binding. Never deliver an old household's reply.
    if preview.selected():
        current, names = preview.response_snapshot(server, account["id"], request)
    else:
        current, names = identity(server, account), {}
    if who != current:
        raise _McpError(-32001, "账号或绑定已变化，请重新进入")
    return preview.display_result(result, current, names) if names else result


def exchange(path, *, timeout=38, server=None, authenticated_id=None, **payload):
    require_enabled()
    if preview.selected() and path != "/play":
        # Only the gateway can authorize moderation, never a nested play request.
        if path != "/feedback" or server is None:
            raise preview.denied()
        actor, handle = preview.moderation(server, authenticated_id)
        if not handle or payload["mutation"]["actor"] != actor:
            raise preview.denied()
        payload["preview_feedback_write"] = True
    root, mode = runtime()
    payload["preview"] = preview.selected()
    payload["commit"] = REVIEW if mode == "review" else APPROVED
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(root / "game.sock")),
                          trust_env=False, timeout=timeout) as client:
            res = client.post("http://localhost" + path, json=payload)
            result = res.json()
    except (httpx.HTTPError, ValueError, OSError):
        raise _McpError(-32603, "茶桌暂时无法连接，请查询当前盘面后再继续") from None
    if res.status_code != 200:
        code = -32603 if res.status_code >= 500 else -32602
        raise _McpError(code, result.get("error", "游戏请求失败"))
    return result


def play(server, account, arguments):
    action = arguments.get("action")
    if action not in TOOLS or not account.get("is_ai"):
        raise _McpError(-32602, "请由小机使用本作 Guide 中的指令，人类请从网页进入")
    params = server._deserialize_object_param(arguments.get("params"), "params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise _McpError(-32602, "params 必须是对象")
    result = call(server, account, dict(tool=action, args=params))
    return ContentResult(result["content"], {"isError": True} if result.get("isError") else {})


def serve(handler, server):
    from . import feedback, stats
    if not enabled():
        handler.close_connection = True
        return handler._send_json({"error": "尚未开放"}, status=404,
                                  extra_headers={"Cache-Control": "no-store", "Connection": "close"})
    path = handler.path
    private = preview.selected()
    if not private and path.startswith(stats.PAGE) and path not in (stats.ACCESS, stats.FEEDBACK):
        return stats.serve(handler, server)
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
               "X-Content-Type-Options": "nosniff"}

    def document(filename, status=200):
        policy = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                  "frame-src 'self'; connect-src 'self'; img-src data: blob:; "
                  "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        html = (ROOT / filename).read_text(encoding="utf-8")
        if filename in ("stats.html", "shell.html"):
            compat = (ROOT / "compat.js").read_text(encoding="utf-8")
            html = html.replace('<script defer src="/kline-tea/author-stats/compat.js"></script>',
                                "<script>" + compat + "</script>")
        if filename == "stats.html":
            html = html.replace('<script defer src="/kline-tea/author-stats/app.js"></script>', '')
            html = html.replace("</body>", "<script>" + (ROOT / "stats.js").read_text() + "</script></body>")
        if private:
            html = html.replace("/* preview */ false", "true")
        data = html.encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Content-Security-Policy", policy)
        for key, value in headers.items():
            handler.send_header(key, value)
        handler.end_headers()
        return handler.wfile.write(data)

    if handler.command == "GET":
        if private and path in (PAGE, stats.PAGE):
            # Navigation cannot carry localStorage Bearer credentials. A neutral
            # challenge fetches the actual document without a URL token or cookie.
            return document("bootstrap.html", 401)
        if not private and path == PAGE:
            return document("shell.html")
    handler.close_connection = True
    headers["Connection"] = "close"

    def reply(value, status=200):
        handler._send_json(value, status=status, extra_headers=headers)

    endpoints = {PAGE + "game", stats.ACCESS, stats.FEEDBACK}
    if private or production():
        endpoints.add(PAGE + "card")
    if private:
        endpoints.update({PAGE, stats.PAGE, stats.STATS, stats.CSV})
    if handler.command != "POST" or path not in endpoints:
        return reply({"error": "入口不可用"}, 404)
    if not handler.headers.get("Origin") or not handler._tarot_origin_allowed():
        return reply({"error": "来源无效"}, 403)
    lengths = handler.headers.get_all("Content-Length", [])
    if (handler.headers.get_content_type() != "application/json" or handler.headers.get("Transfer-Encoding")
            or len(lengths) != 1 or len(lengths[0]) > 6 or not lengths[0].isascii()
            or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= 131072):
        return reply({"error": "请求格式无效"}, 400)
    try:
        raw = handler.rfile.read(int(lengths[0]))
        if len(raw) != int(lengths[0]):
            raise ValueError()
        token = server._extract_bearer(handler.headers)
        account = (preview.authenticate(server, token, ai=False) if private
                   else server._current_account(token, read_only=path == PAGE + "card"))
        if account.get("is_ai"):
            return reply({"error": "仅限人类账号"}, 403)
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError()
        if path == PAGE + "card":
            if data:
                raise ValueError()
            # Keep the entry available if the isolated worker is busy or offline.
            try:
                result = call(server, account, {"save_count": True}, timeout=0.2)
            except _McpError as exc:
                if exc.code not in (-32602, -32603):
                    raise
                result = None
            if private:
                preview.authenticate(server, token, ai=False)
            count = result.get("save_count") if isinstance(result, dict) else None
            valid = type(count) is int and count >= 0 and (not private or count <= 1)
            return reply(card(count if valid else "--"))
        if private:
            if path in (PAGE, stats.PAGE) and data:
                raise ValueError()
            if path == PAGE:
                return document("shell.html")
            if path.startswith(stats.PAGE) and not server._can_view_game_stats(GAME, account["id"]):
                raise preview.denied()
            if path == stats.PAGE:
                return document("stats.html")
            if path in (stats.STATS, stats.CSV):
                return stats._api(handler, server, account, path, data, reply)
        if handler.path == stats.ACCESS:
            if data:
                raise ValueError()
            return reply(feedback.access(server, account), 200)
        if handler.path == stats.FEEDBACK:
            action = data.pop("action", "list")
            if action not in ("list", "reply", "close"):
                raise ValueError()
            tool = "feedback" if action == "list" else "feedback_" + action
            return reply(feedback.execute(server, account, tool, data), 200)
        if data.keys() - {"path", "body", "intent"}:
            raise ValueError()
        if data.get("path") == "/api/my-feedback":
            params = data.get("body", {})
            if not isinstance(params, dict):
                raise ValueError()
            return reply(feedback.execute(server, account, "my_feedback", params), 200)
        result = call(server, account, data)
        if private:
            preview.authenticate(server, token, ai=False)
        return reply(result, 400 if isinstance(result, dict) and result.get("error") else 200)
    except _McpError as exc:
        return reply({"error": exc.message}, {-32001: 401, -32003: 403, -32602: 400}.get(exc.code, 503))
    except (ValueError, RecursionError):
        return reply({"error": "参数无效"}, 400)
    except sqlite3.Error:
        return reply({"error": "暂时无法验证绑定"}, 503)

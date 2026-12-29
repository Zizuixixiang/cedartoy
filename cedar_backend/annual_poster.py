"""Short-lived access to a single machine's printable annual summary."""
from datetime import timedelta
import hashlib
import json
import re
import secrets
import threading

from . import annual

ORIGIN = "https://toy.cedarstar.org"
PAGE = "/annual/poster"
API = "/api/annual/poster"
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff", "Cross-Origin-Resource-Policy": "same-origin"}
LIMIT = 4096
_lock = threading.Lock()
_links = {}  # token digest -> (deadline, owner, year, snapshot digest), never images or reports


def _fields(row, *, text=(), counts=(), flags=()):
    # Never pass through nested archive objects, even under a known field name.
    result = {}
    for keys, kind in ((text, str), (counts, int), (flags, bool)):
        for key in keys:
            if row.get(key) is not None:
                if type(row[key]) is not kind:
                    raise ValueError
                result[key] = row[key]
    return result


def _project(source):
    profile = _fields(source["profile"], text=("name", "avatar", "joined"),
                      counts=("days_here", "rank", "category_rank"), flags=("is_ai",))
    if not profile.get("is_ai") or len(profile) != 7 or source.get("pending"):
        raise ValueError
    data = _fields(source, text=("title",), counts=("year", "active_days", "game_count"))
    data["profile"] = profile
    data["games"] = [_fields(g, text=("name", "record"), counts=("days",)) for g in source["games"][:3]]
    notes = source.get("highlights", {})
    data["highlights"] = {}
    for key, counts, text, flags in (
        ("mind", ("completed", "completion_days", "peak", "test_days", "talk_days", "submissions"), (), ()),
        ("duel", ("finished", "wins", "variants", "top_count"), ("top",), ("tied",)),
        ("soup", ("solved_games", "asks", "wins"), (), ("cumulative",)),
    ):
        if notes.get(key):
            data["highlights"][key] = _fields(notes[key], counts=counts, text=text, flags=flags)
    # printPoster displays only the first available memory.
    if source.get("moment"):
        data.update(_fields(source, text=("moment",)))
    elif source.get("active_streak"):
        data.update(_fields(source, text=("streak_from", "streak_to"), counts=("active_streak",)))
    elif source.get("peak_month"):
        data.update(_fields(source, counts=("peak_month",)))
        data["months"] = [_fields(m, counts=("month", "active_days")) for m in source["months"]
                          if m["month"] == data["peak_month"]][:1]
    if source.get("preview"):
        as_of = source["preview"]["as_of"]
        if not isinstance(as_of, str):
            raise ValueError
        data["preview"] = {"as_of": as_of[:16]}
    return data


def _snapshot(uid, params, db_connect):
    try:
        source = annual._dispatch({"id": uid, "is_ai": True}, "poster", params, db_connect, tuple)
        data = _project(source)
        # A rebuilt preview or new binding must not upgrade an old link.
        binding = source["partners"][0]["pair"] if "preview" in data else None
        stamp = hashlib.sha256(json.dumps([binding, data], sort_keys=True).encode()).digest()
        return data, stamp
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, RecursionError):
        raise annual.Error("海报暂时无法生成。", 503) from None


def issue(user, params, db_connect):
    uid = int(user["id"])
    data, stamp = _snapshot(uid, params, db_connect)
    token = secrets.token_urlsafe(32)
    with _lock:
        now = annual.datetime.now(annual.BJ)
        deadline = now + timedelta(minutes=15)
        if "preview" in data:
            from . import annual_preview
            deadline = min(deadline, annual_preview.OPEN)
            if deadline <= now:
                raise annual.Error("预览已结束。", 403)
        for key in [k for k, link in _links.items() if link[0] <= now]:
            del _links[key]
        if len(_links) >= LIMIT:
            raise annual.Error("海报链接暂时已满，请稍后重试。", 503)
        _links[hashlib.sha256(token.encode()).digest()] = (deadline, uid, data["year"], stamp)
    return {"url": ORIGIN + PAGE + "#" + token, "expires_at": deadline.isoformat()}


def _redeem(token, db_connect):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    key = hashlib.sha256(token.encode()).digest()
    with _lock:
        link = _links.get(key)
        if not link:
            return None
        deadline, uid, year, stamp = link
        if deadline <= annual.datetime.now(annual.BJ):
            del _links[key]
            return None
    # Re-run account, archive and preview checks outside the cache lock.
    try:
        data, current = _snapshot(uid, {"year": year}, db_connect)
    except annual.Error:
        current = None
    with _lock:
        left = (deadline - annual.datetime.now(annual.BJ)).total_seconds()
        if left <= 0 or current != stamp or _links.get(key) != link:
            _links.pop(key, None)
            return None
    return data, int(left * 1000)


def serve(handler, db_connect):
    result = None
    try:
        headers = handler.headers
        length = int(headers.get("Content-Length", 0))
        # A no-referrer POST can carry an opaque Origin. In that case
        # require the browser's same-origin fetch metadata as well.
        origin = headers.get("Origin")
        site = headers.get("Sec-Fetch-Site")
        if (handler.path == API and not headers.get("Transfer-Encoding") and 0 < length <= 256
                and headers.get("Content-Type", "").split(";")[0].strip().lower() == "application/json"
                and site in (None, "same-origin")
                and (origin in (None, ORIGIN) or (origin == "null" and site == "same-origin"))):
            body = json.loads(handler.rfile.read(length).decode("utf-8"))
            if isinstance(body, dict) and set(body) == {"token"}:
                result = _redeem(body["token"], db_connect)
        else:
            handler.close_connection = True
    except (ValueError, RecursionError):
        handler.close_connection = True
    # The general MCP JSON writer enables CORS for every origin.
    payload = json.dumps(result[0] if result else {}, ensure_ascii=False).encode()
    handler.send_response(200 if result else 404)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(payload)))
    for name, value in HEADERS.items():
        handler.send_header(name, value)
    if result:
        handler.send_header("X-Poster-TTL-Ms", str(result[1]))
    handler.end_headers()
    handler.wfile.write(payload)

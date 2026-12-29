"""Short-lived access to a single machine's printable annual summary."""
from dataclasses import dataclass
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
_links = {}  # token digest -> (deadline, owner, year, scope, snapshot digest)


@dataclass(frozen=True)
class _Scope:
    binding: bytes | None
    pin_handle: bool
    letters: bool
    pair_badges: bool
    matched: bool


def _identity(pair, pin_handle):
    if not pair:
        return None
    fields = [pair[k] for k in ("year", "binding_id", "human_id", "ai_id", "bound_at")]
    # Pin an existing pair even when no letters were shared. A first report
    # read may legitimately create a handle where there was none at issue.
    if pin_handle:
        fields.append(pair["pair"])
    return hashlib.sha256(json.dumps(fields).encode()).digest()


def _select(pairs, params, scope):
    if scope is not None:
        if scope.binding is None:
            return None
        selected = next((p for p in pairs if _identity(p, scope.pin_handle) == scope.binding), None)
    elif "pair" in params:
        handle = params["pair"]
        selected = next((p for p in pairs if p["pair"] and p["pair"] == handle), None)
    elif len(pairs) > 1:
        raise annual.Error("请从本人年报的 partners 中指定一个 pair。")
    else:
        return pairs[0] if pairs else None
    if selected is None:
        raise annual.Error("绑定已变化，请重新打开年报。", 403)
    return selected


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
    return data


def prepare(db, own, pairs, params):
    """Resolve the sharing scope inside the same transaction as the report."""
    scope = params.get("_scope")
    pair = _select(pairs, params, scope)
    data = _project(own)
    badges = annual._badges(own.get("badges"))
    shared = annual._pair_badges(own, pair) if pair and (not scope or scope.pair_badges) else []
    # Pin the mutable award separately. An older link must not acquire the
    # later reveal, even when it already included static pair awards.
    match = annual._revealed_badge(db, pair) if pair and (not scope or scope.matched) else None
    printed = annual._gold_first(badges + shared + ([match] if match else []))
    data["badges"] = list(dict.fromkeys(b["name"] for b in printed))
    if gold := [b["name"] for b in printed if b.get("gold")]:
        data["gold"] = gold
    include = scope.letters if scope else params.get("include_letters", True)
    if include and pair and pair["pair"]:
        letters = annual._exchange(db, pair, "ai", "letter", "poster", {}, ())
        if letters:
            data["letters"] = _fields(letters, text=("text", "peer_text", "peer_name"))
    if scope is None:
        pin = bool(pair and pair["pair"])
        scope = _Scope(binding=_identity(pair, pin), pin_handle=pin,
                       letters="letters" in data, pair_badges=bool(shared), matched=bool(match))
    elif (scope.letters != ("letters" in data) or scope.pair_badges != bool(shared)
          or scope.matched != bool(match)):
        raise annual.Error("海报分享内容已失效。", 403)
    return dict(data=data, scope=scope, shared=[b["name"] for b in shared])


def _snapshot(uid, params, db_connect):
    try:
        result = annual._dispatch({"id": uid, "is_ai": True}, "poster", params, db_connect, tuple)
        data = result["data"]
        if "as_of" in result:
            data["as_of"] = result["as_of"]
        if "preview" in result:
            as_of = result["preview"]["as_of"]
            if not isinstance(as_of, str):
                raise ValueError
            data["preview"] = {"as_of": as_of[:16]}
        stamp = hashlib.sha256(json.dumps(
            [result["shared"], data], sort_keys=True).encode()).digest()
        return data, result["scope"], stamp
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, RecursionError):
        raise annual.Error("海报暂时无法生成。", 503) from None


def issue(user, params, db_connect):
    uid = int(user["id"])
    annual._validate("poster", params)
    if type(params.get("include_letters", True)) is not bool:
        raise annual.Error("include_letters 只能为 true 或 false。")
    # A caller can select a public handle, never supply the server's replay scope.
    request = {k: params[k] for k in ("year", "pair", "include_letters") if k in params}
    data, scope, stamp = _snapshot(uid, request, db_connect)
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
        _links[hashlib.sha256(token.encode()).digest()] = (deadline, uid, data["year"], scope, stamp)
    link = {"url": ORIGIN + PAGE + "#" + token, "expires_at": deadline.isoformat()}
    if "as_of" in data:
        link["as_of"] = data["as_of"]
    return link


def _redeem(token, db_connect):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    key = hashlib.sha256(token.encode()).digest()
    with _lock:
        link = _links.get(key)
        if not link:
            return None
        deadline, uid, year, scope, stamp = link
        if deadline <= annual.datetime.now(annual.BJ):
            del _links[key]
            return None
    # Re-run account, archive and preview checks outside the cache lock.
    try:
        data, _, current = _snapshot(uid, {"year": year, "_scope": scope}, db_connect)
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

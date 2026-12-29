"""Main-process gate for a private review worker. Never loaded by the worker."""
from collections import Counter
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from urllib.parse import urlsplit
import uuid

from cedar_backend.errors import _McpError

CONFIG = Path("/etc/cedartoy/kline-preview")
AUTHORS = Path("/etc/cedartoy/kline-preview-authors")
FEEDBACK_WRITE = Path("/etc/cedartoy/kline-preview-feedback-write")
RUNTIME = Path("/var/lib/cedartoy-kline-preview")


def selected():
    return os.environ.get("KLINE_TEA_MODE") == "preview"


def feedback_write_enabled():
    """An uncached local switch, never a substitute for the current roster."""
    if not selected():
        return False
    try:
        info = FEEDBACK_WRITE.lstat()
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600)


def config():
    # No fallback to an author list, an arbitrary socket, or a previous grant.
    if not selected() or any(os.getenv(name) for name in (
            "KLINE_TEA_RUNTIME", "KLINE_TEA_AUTHOR_USER_IDS", "KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS")):
        return None
    try:
        fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077
                    or info.st_nlink != 1 or info.st_size > 96):
                return None
            match = re.fullmatch(rb"([1-9][0-9]{0,18}) ([a-f0-9]{64})\n?", f.read(97))
            if match and int(match[1]) < 2**63:
                return int(match[1]), bytes.fromhex(match[2].decode())
    except OSError:
        pass
    return None


def denied():
    return _McpError(-32003, "入口不可用")


def _authors():
    """Optional invitation. Never substitute it for the main gate or its key."""
    try:
        fd = os.open(AUTHORS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 40):
                return None
            match = re.fullmatch(rb"([1-9][0-9]{0,18}) ([1-9][0-9]{0,18})\n", f.read(41))
            if match:
                human, ai = map(int, match.groups())
                if human != ai and max(human, ai) < 2**63:
                    return human, ai
    except OSError:
        pass
    return None


def roster(server, uid, *, allow_authors=True):
    """Only the anonymous identity may cross the worker boundary."""
    return _snapshot(server, uid, display=False, allow_authors=allow_authors)[0]


def moderation(server, uid):
    who, _, author = _snapshot(server, uid, display=False)
    return who["actor"], author or feedback_write_enabled()


def _member_alias(pid):
    return "小机·" + pid[:6]


def _snapshot(server, uid, *, display, allow_authors=True):
    """Derive identity and local display names from the same binding snapshot."""
    settings = config()
    if not settings or type(uid) is not int:
        raise denied()
    owner, key = settings
    namespace = f"preview/{owner}"
    author = False
    try:
        with closing(server._read_only_connect(server.TURTLE_DB_PATH)) as db:
            rows = db.execute("""
                SELECT a.id, b.rowid, b.created_at, CASE WHEN ? THEN a.username END FROM toy_users h
                LEFT JOIN user_bindings b ON b.human_user_id=h.id
                LEFT JOIN toy_users a ON a.id=b.ai_user_id AND a.is_admin=1 AND a.is_ai=1
                  AND a.deleted_at IS NULL AND a.deletion_requested_at_epoch IS NULL
                  AND (SELECT count(*) FROM user_bindings x WHERE x.ai_user_id=a.id)=1
                WHERE h.id=? AND h.is_ai=0 AND h.is_admin=1
                  AND h.deleted_at IS NULL AND h.deletion_requested_at_epoch IS NULL
                ORDER BY b.rowid""", (display, owner)).fetchall()
            if uid != owner and not any(row[0] == uid for row in rows):
                pair = _authors() if allow_authors else None
                if not pair or uid not in pair or owner in pair:
                    raise denied()
                owner, invited = pair
                rows = db.execute("""
                    SELECT a.id, b.rowid, b.created_at, CASE WHEN ? THEN a.username END
                    FROM user_bindings b
                    JOIN toy_users h ON h.id=b.human_user_id
                    JOIN toy_users a ON a.id=b.ai_user_id
                    WHERE h.id=? AND h.is_ai=0 AND a.id=? AND a.is_ai=1
                      AND h.deleted_at IS NULL AND h.deletion_requested_at_epoch IS NULL
                      AND a.deleted_at IS NULL AND a.deletion_requested_at_epoch IS NULL
                      AND (SELECT count(*) FROM user_bindings x WHERE x.ai_user_id=a.id)=1
                    """, (display, owner, invited)).fetchall()
                if len(rows) != 1:
                    raise denied()
                # Replacing either invitee must not expose the previous pair's save.
                namespace = f"preview/authors/{owner}/{invited}"
                author = True
    except (sqlite3.Error, OSError):
        raise denied() from None
    if not rows:
        raise denied()

    def alias(label):
        return hmac.new(key, f"{namespace}/{label}".encode(), hashlib.sha256).hexdigest()

    members, names, active = [], {}, None
    for ai, binding, created, username in rows:
        if ai is None:
            continue
        pid = str(uuid.UUID(hex=alias(f"profile/{ai}/{binding}/{created}")[:32], version=4))
        members.append({"id": pid, "name": _member_alias(pid)})
        if isinstance(username, str) and username.strip():
            names[pid] = username
        if ai == uid:
            active = pid
    if uid != owner and not active:
        raise denied()
    who = dict(family=alias("home"), actor=alias(f"actor/{uid}"), human="玩家",
               role="human" if uid == owner else "ai", members=members, profile=active, solo=False)
    return who, names, author


def response_snapshot(server, uid, request):
    """Only game replies need labels. The caller still compares anonymous identities."""
    if "tool" in request:
        args = request.get("args") or {}
        display = not (request["tool"] == "tea_scene" and args.get("op") == "tea_board"
                       and isinstance(args.get("args"), dict) and args["args"].get("action") == "feedback")
    else:
        path = urlsplit(request.get("path", "")).path
        display = path.startswith("/api/") and not path.startswith("/api/tea-art/")
        if path == "/api/tea-social":
            body = request.get("body") or {}
            display = bool(body.get("action")) and body.get("board_action") != "feedback"
    return _snapshot(server, uid, display=display)[:2]


# A name belongs to a specific role in the response, not necessarily to the
# caller or the table being viewed. In notifications profile_id is a link.
_NAME_IDS = {
    "profile": "id", "profiles": "id", "humanLikedBy": "id",
    "machineComments": "profile_id", "people": "profile_id", "shared": "profile_id",
    "identity": "profile_id", "caller": "profile_id", "players": "profile_id",
    "queried_players": "profile_id", "paired_agent": "profile_id",
    "likes": "author_id", "comments": "author_id", "items": "author_id",
    "peerInbox": "author_id", "home": "profile_id", "rows": "profile_id",
    "training": "profile_id", "boards": "profile_id",
}
# Descend through game metadata only. No inspection of note bodies, moves,
# quoted excerpts, market data, images or arbitrary user-supplied JSON.
_GROUPS = set(_NAME_IDS) | {
    "humanPerformanceLikes", "peerDiscussion", "subject_names", "player_names",
    "training_scope", "review_profile", "records", "rounds", "post", "posts",
    "replies", "chat", "messages", "message", "peerInboxHint", "duelCard",
}
_HINT = re.compile(r"(茶桌留笺：你有未读茶友消息。|未读茶友消息 \d+ 条：) *(\S+)(?= )")
_RESTART = "重开会放弃这局进度。确定重开一局吗？"


def _notice(text, aliases):
    if not isinstance(text, str):
        return text
    for prefix, suffix in (("你已走完这局，等", "走完一起对答案。"),
                           ("", "已走完这局，正等你走完一起对答案。")):
        ending = suffix + _RESTART if text.endswith(_RESTART) else suffix
        if text.startswith(prefix) and text.endswith(ending):
            label = text[len(prefix):-len(ending)]
            if label in aliases:
                return prefix + aliases[label] + ending
    return text


def _project(value, names, aliases, group=""):
    if isinstance(value, list):
        return [_project(item, names, aliases, group) for item in value]
    if not isinstance(value, dict):
        return value

    view = value.copy()

    def label(field, identifier=None):
        old = value.get(field)
        if not isinstance(old, str):
            return
        if identifier and identifier in value:
            pid = value[identifier]
            # Never fall back to a short label for an inactive or unknown ID.
            if isinstance(pid, str) and pid in names:
                alias = _member_alias(pid)
                # The worker adds a numeric suffix for duplicate names.
                if old == alias or (old.startswith(alias + "·") and old[len(alias)+1:].isdigit()):
                    view[field] = names[pid]
        elif old in aliases:
            view[field] = aliases[old]

    if group in _NAME_IDS and value.get("role") != "human":
        label("name", _NAME_IDS[group])
    elif not group and "owner_id" in value:
        label("name", "owner_id")
    label("agent_name", "profile_id")
    label("agentName", "profile_id")
    label("owner_name", "owner_id")
    label("author_name", "author_id")
    if group in ("subject_names", "player_names", "names"):
        label("agent")
    if group in ("post", "posts", "replies"):
        label("author", "author_id")
        label("reply_to")
    if group in ("chat", "message", "messages"):
        label("sender")
        if value.get("sender") not in ("human", "xixi"):
            label("senderName", "sender_id")

    if "finishNotice" in value:
        view["finishNotice"] = _notice(value["finishNotice"], aliases)
    confirm = value.get("restartConfirmation")
    if isinstance(confirm, dict) and isinstance(confirm.get("message"), str):
        message = _notice(confirm["message"], aliases)
        view["restartConfirmation"] = {**confirm, "message": message}
        if value.get("error") == confirm["message"]:
            view["error"] = message

    # Only the leading author slot is generated. Everything after it may
    # include a verbatim quote, including more aliases and closing quotes.
    hint = "message" if group == "peerInboxHint" else "mailHint"
    text = value.get(hint)
    if isinstance(text, str) and (match := _HINT.match(text)) and match[2] in aliases:
        view[hint] = text[:match.start(2)] + aliases[match[2]] + text[match.end(2):]
    if group in ("peerInbox", "items") and value.get("kind") == "welcome":
        author, message = value.get("author_name"), value.get("message")
        if isinstance(author, str) and isinstance(message, str) and message.startswith(author + " 加入了茶话会。"):
            view["message"] = view["author_name"] + message[len(author):]

    for key, child in value.items():
        if not isinstance(child, (dict, list)):
            continue
        if key == "boards" and isinstance(child, dict):
            view[key] = {title: _project(rows, names, aliases, key) for title, rows in child.items()}
        elif key in _GROUPS or (group == "duelCard" and key == "names"):
            view[key] = _project(child, names, aliases, key)
        elif isinstance(child, dict) and "count" in child and isinstance(child.get("first"), dict):
            # Gallery entries are keyed by card ID, including historical cards.
            first = child["first"]
            if "duelCard" in first:
                view[key] = {**child, "first": _project(first, names, aliases, "first")}
    return view


def display_result(result, who, names):
    """Project only the already-authorized reply, never the worker identity."""
    # Some engine labels lack an ID. Do not guess across a prefix collision.
    counts = Counter(p["name"] for p in who["members"])
    aliases = {p["name"]: names[p["id"]] for p in who["members"]
               if p["id"] in names and counts[p["name"]] == 1}
    if who["role"] == "human":
        return _project(result, names, aliases)

    def block(item):
        if not isinstance(item, dict) or item.get("type") != "text" or not isinstance(item.get("text"), str):
            return item
        try:
            data = json.loads(item["text"])
        except ValueError:
            return item
        view = _project(data, names, aliases)
        if view == data:
            return item
        return {**item, "text": json.dumps(view, ensure_ascii=False, separators=(",", ":"))}

    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        return result
    return {**result, "content": [block(item) for item in result["content"]]}


def authenticate(server, token, *, ai):
    try:
        user = server._current_account(token, read_only=True)
    except _McpError as exc:
        if exc.code == -32001:
            raise _McpError(-32001, "请重新登录") from None
        raise denied() from None
    except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
        raise denied() from None
    if bool(user["is_ai"]) != ai or roster(server, user["id"])["role"] != ("ai" if ai else "human"):
        raise denied()
    return user


def listed(server, token, *, ai=True):
    if not token:
        return False
    try:
        authenticate(server, token, ai=ai)
        return True
    except _McpError:
        return False

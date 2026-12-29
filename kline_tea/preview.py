"""Main-process gate for a private review worker. Never loaded by the worker."""
from contextlib import closing
import hashlib
import hmac
import os
from pathlib import Path
import re
import sqlite3
import stat
from urllib.parse import urlsplit
import uuid

from cedar_backend.errors import _McpError

CONFIG = Path("/etc/cedartoy/kline-preview")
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


def roster(server, uid):
    """Only the anonymous identity may cross the worker boundary."""
    return _snapshot(server, uid, display=False)[0]


def _snapshot(server, uid, *, display):
    """Derive identity and local display names from the same binding snapshot."""
    settings = config()
    if not settings:
        raise denied()
    owner, key = settings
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
                ORDER BY b.rowid""", (display and uid == owner, owner)).fetchall()
    except (sqlite3.Error, OSError):
        raise denied() from None
    if not rows or type(uid) is not int:
        raise denied()

    def alias(label):
        return hmac.new(key, f"preview/{owner}/{label}".encode(), hashlib.sha256).hexdigest()

    members, names, active = [], {}, None
    for ai, binding, created, username in rows:
        if ai is None:
            continue
        pid = str(uuid.UUID(hex=alias(f"profile/{ai}/{binding}/{created}")[:32], version=4))
        members.append({"id": pid, "name": "小机·" + pid[:6]})
        if isinstance(username, str) and username.strip():
            names[pid] = username
        if ai == uid:
            active = pid
    if uid != owner and not active:
        raise denied()
    who = dict(family=alias("home"), actor=alias(f"actor/{uid}"), human="玩家",
               role="human" if uid == owner else "ai", members=members, profile=active, solo=False)
    return who, names


def web_snapshot(server, uid, request):
    path = urlsplit(request.get("path", "")).path
    display = path in ("/api/profiles", "/api/solo/watch", "/api/replays", "/api/player/v3", "/api/solo")
    return _snapshot(server, uid, display=display)


def display_profiles(result, names):
    """Project only the web profile fields, leaving worker data and free text intact."""
    if not isinstance(result, dict) or result.get("error"):
        return result

    def display(profile):
        if isinstance(profile, dict) and "name" in profile:
            pid = profile.get("id")
            if isinstance(pid, str) and pid in names:
                return {**profile, "name": names[pid]}
        return profile

    view = result.copy()
    if "profile" in view:
        view["profile"] = display(view["profile"])
    if isinstance(view.get("profiles"), list):
        view["profiles"] = [display(p) for p in view["profiles"]]
    return view


def authenticate(server, token, *, ai):
    try:
        user = server._current_account(token, read_only=True)
    except _McpError as exc:
        if exc.code == -32001:
            raise _McpError(-32001, "请重新登录") from None
        raise denied() from None
    except (OSError, sqlite3.Error):
        raise denied() from None
    if bool(user["is_ai"]) != ai or roster(server, user["id"])["role"] != ("ai" if ai else "human"):
        raise denied()
    return user


def listed(server, token):
    if not token:
        return False
    try:
        authenticate(server, token, ai=True)
        return True
    except _McpError:
        return False

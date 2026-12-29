"""Private 2026 preview. The serving process never opens the statistics sources."""
from contextlib import closing, contextmanager
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

from . import annual

ROOT = Path("/run/cedartoy-annual-preview")
FILE = "preview.sqlite3"
OPEN = datetime(2027, 1, 1, tzinfo=annual.BJ)
IDS = {"human_id", "ai_id", "binding_id"}


@contextmanager
def directory(*, exclusive=False):
    # Serialize removal/publication against open SQLite handles, including journals.
    fd = os.open(ROOT, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_mode & 0o022:
            raise ValueError("预览目录权限不安全")
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("配置字段重复")
    return obj


def config():
    fd = os.open(ROOT/"allow.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022 or info.st_size > 4096:
            raise ValueError("预览配置文件无效")
        obj = json.loads(src.read(4097), object_pairs_hook=_unique)
    if (not isinstance(obj, dict) or set(obj) != IDS | {"year", "bound_at"}
            or type(obj["year"]) is not int or obj["year"] != 2026
            or any(type(obj[k]) is not int or not 0 < obj[k] < 2**63 for k in IDS)
            or obj["human_id"] == obj["ai_id"]
            or not isinstance(obj["bound_at"], str) or not obj["bound_at"].strip()):
        raise ValueError("预览配置无效")
    return obj


def check_binding(db, allow):
    if not db.execute("""
        SELECT 1 FROM user_bindings b
        JOIN toy_users h ON h.id=b.human_user_id AND h.is_ai=0
        JOIN toy_users a ON a.id=b.ai_user_id AND a.is_ai=1
        WHERE b.id=:binding_id AND b.human_user_id=:human_id AND b.ai_user_id=:ai_id
          AND b.created_at=:bound_at AND h.deleted_at IS NULL AND a.deleted_at IS NULL
          AND h.deletion_requested_at_epoch IS NULL AND a.deletion_requested_at_epoch IS NULL
    """, allow).fetchone():
        raise ValueError("原绑定或账号已失效")


def _read(db, allow):
    (payload, checksum), = db.execute("SELECT payload,checksum FROM snapshot")
    if hashlib.sha256(payload).digest() != checksum:
        raise ValueError("预览已损坏")
    data = json.loads(payload)
    if data["allow"] != allow or not data["pair"].startswith("preview-"):
        raise ValueError("预览配置已变更")
    # An incomplete database must not enable even the read-only pages.
    db.execute("SELECT pair,kind,role,revision,submitted,content FROM annual_entries LIMIT 0")
    return data


def _dispatch(db, data, role, action, params, catalog):
    annual._validate(action, params)
    if action == "options":
        return {"options": catalog()}
    if action == "years":
        return dict(years=[2026], pending=None)
    year = params.get("year", 2026 if action == "report" else None)
    if type(year) is not int or year != 2026:
        raise annual.Error("这一年的个人报告尚未归档或不在册。", 404)
    own = data[role]
    if action == "report":
        peer = data["human" if role == "ai" else "ai"]
        return dict(year=year, **own, partners=[dict(pair=data["pair"], name=peer["profile"]["name"])])
    if params.get("pair") != data["pair"]:
        raise annual.Error("绑定已变化，请重新打开年报。", 403)
    pair = dict(data["allow"], pair=data["pair"])
    return annual._interact(db, pair, role, action, params, catalog)


def execute(user, action, params, db_connect, catalog):
    """Return None for any unavailable or unauthorized preview (normal opening notice)."""
    role = "ai" if user["is_ai"] else "human"
    try:
        with directory():
            allow = config()
            if int(user["id"]) != allow[role+"_id"]:
                return None
            path = ROOT/FILE
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                return None
            with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True)) as db, db, closing(db_connect()) as src:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN" if action in ("years", "report", "status", "options") else "BEGIN IMMEDIATE")
                src.execute("PRAGMA query_only=ON")
                check_binding(src, allow)
                data = _read(db, allow)
                result = _dispatch(db, data, role, action, params, catalog)
                # Recheck after any lock wait/decryption, before returning or committing.
                check_binding(src, allow)
                now = annual.datetime.now(annual.BJ)
                if (now.year != 2026 or data["generated"] > now.timestamp()
                        or config() != allow or not os.path.samestat(info, path.lstat())):
                    raise ValueError("预览已失效")
                result["preview"] = dict(
                    as_of=data["as_of"], roster_date=data["roster_date"], expires_in=(OPEN-now).total_seconds(),
                    notice="预览 · 足迹截至 "+data["as_of"]+"（北京时间），按预览日在册排名，互动不带入正式版。")
                return result
    except annual.DeeptalkError:
        raise annual.Error("年报暂时无法读取或保存，请稍后重试。", 503) from None
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None

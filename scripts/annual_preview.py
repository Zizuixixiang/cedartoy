"""Build, refresh or remove the isolated two-account preview. Never run the annual publisher."""
import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import tempfile

from cedar_backend import annual, annual_preview as preview, operations_statistics as stats
from scripts import annual_reports as job
from scripts.operations_statistics import load_key


def _profiles(accounts, allow, now, completed, end):
    # Rank the whole current roster, project personal fields only for the two owners.
    with closing(stats.read_only(accounts)) as db:
        db.execute("BEGIN")
        preview.check_binding(db, allow)
        soup = job.annual_records.soup_snapshot(db, 2026, end, [allow["human_id"], allow["ai_id"]])
        rows = db.execute("""
            WITH ranks AS (
                SELECT id,row_number() OVER (ORDER BY created_at,id) AS overall,
                    row_number() OVER (PARTITION BY is_ai ORDER BY created_at,id) AS category
                FROM toy_users WHERE deleted_at IS NULL AND is_ai IN (0,1) AND created_at<=?
            )
            SELECT u.id,u.is_ai,u.username,u.avatar_type,u.avatar_value,u.created_at,r.overall,r.category
            FROM ranks r JOIN toy_users u ON u.id=r.id WHERE r.id IN (?,?)
        """, (now.strftime("%Y-%m-%d %H:%M:%S"), allow["human_id"], allow["ai_id"]))
        profiles = {row[0]: job._profile(*row, now.date()+timedelta(days=1), completed, soup) for row in rows}
        if len(profiles) != 2:
            raise ValueError("预览账号不在册")
        return profiles


def _encode(data):
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
    return payload, hashlib.sha256(payload).digest()


def _existing(target):
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("预览文件权限不安全")
    return sqlite3.connect(target.as_uri()+"?mode=rw", uri=True)


def _verify(data, accounts):
    with closing(stats.read_only(accounts)) as db:
        preview.check_binding(db, data["allow"])
    if preview.config() != data["allow"] or annual.datetime.now(stats.BJ).year != 2026:
        raise ValueError("预览配置或年份已变化")


def _publish(data, accounts, refresh):
    target = preview.ROOT/preview.FILE
    with preview.directory(exclusive=True):
        if refresh:
            # Keep the same SQLite file, pair and AEAD context. No entry or key access.
            with closing(_existing(target)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                old = preview._read(db, data["allow"])
                if old["generated"] > data["generated"] or old["as_of"] > data["as_of"]:
                    raise ValueError("拒绝回退预览")
                data["pair"] = old["pair"]
                db.execute("UPDATE snapshot SET payload=?,checksum=?", _encode(data))
                _verify(data, accounts)
            return
        fd, name = tempfile.mkstemp(dir=preview.ROOT, prefix=".building-")
        os.close(fd)
        stage = Path(name)
        try:
            with closing(sqlite3.connect(stage)) as db, db:
                db.execute("CREATE TABLE snapshot(payload BLOB NOT NULL, checksum BLOB NOT NULL)")
                db.execute(annual.ENTRIES_SQL)
                db.execute("INSERT INTO snapshot VALUES(?,?)", _encode(data))
            _verify(data, accounts)
            # Publish atomically without replacing a live exchange.
            os.link(stage, target)
        finally:
            stage.unlink()


def generate(accounts, sessions, statistics, key_file, *, duel=None, tarot=None, refresh=False):
    now = annual.datetime.now(stats.BJ)
    if now.year != 2026:
        raise ValueError("仅限北京时间 2026 年生成预览")
    with preview.directory():
        allow = preview.config()
        if not refresh and (preview.ROOT/preview.FILE).exists():
            raise FileExistsError("预览已存在")
    with closing(stats.read_only(accounts)) as db:
        preview.check_binding(db, allow)
    roster = [(allow["human_id"], 0), (allow["ai_id"], 1)]
    start = stats.midnight(date(2026, 1, 1))
    with closing(stats.read_only(statistics)) as src:
        src.execute("BEGIN")
        end = stats.checkpoint(src)
        # Day buckets cannot be sliced within a day. Never use a future checkpoint.
        if not end or not start < end <= now.timestamp():
            raise ValueError("统计采集时间无效")
        result = job._activity(src, load_key(key_file), roster, start, end)
        if result is None:
            raise ValueError("暂无可用统计覆盖")
    with closing(stats.read_only(sessions)) as src:
        completed = job._completed(src, start, end, [uid for uid, _ in roster])
    profiles = _profiles(accounts, allow, now, completed, end)
    reports = job.build_reports(result, roster, start, end, accounts, sessions, duel, tarot, profiles)
    as_of = datetime.fromtimestamp(end, stats.BJ).strftime("%Y-%m-%d %H:%M:%S")
    data = dict(allow=allow, generated=now.timestamp(), roster_date=str(now.date()), as_of=as_of,
                pair="preview-"+secrets.token_urlsafe(18))
    for uid, ai in roster:
        data["ai" if ai else "human"] = dict(profile=profiles[uid], **reports[uid])
    _publish(data, accounts, refresh)
    return "已生成两份预览，足迹截至北京时间 "+as_of


class PreviewInUse(PermissionError):
    """The operator requested ordinary cleanup of a nonempty exchange."""


def clean(*, discard_interactions=False):
    with preview.directory(exclusive=True):
        target = preview.ROOT/preview.FILE
        if target.exists() and not discard_interactions:
            with closing(_existing(target)) as db:
                if db.execute("SELECT 1 FROM annual_entries LIMIT 1").fetchone():
                    raise PreviewInUse("已有互动，拒绝清理。请用 --refresh 保留互动并更新")
        for suffix in ("", "-journal", "-wal", "-shm"):
            (preview.ROOT/(preview.FILE+suffix)).unlink(missing_ok=True)
    return "已清理预览快照和互动，保留 allow.json"


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    job.add_sources(parser)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--clean", action="store_true", help="清除空预览，保留配置")
    mode.add_argument("--refresh", action="store_true", help="刷新同一绑定的快照，保留互动")
    parser.add_argument("--discard-interactions", action="store_true", help="确认清除所有试用互动，仅配合 --clean")
    args = vars(parser.parse_args())
    discard = args.pop("discard_interactions")
    if discard and not args["clean"]:
        parser.error("--discard-interactions 只能配合 --clean")
    try:
        print(clean(discard_interactions=discard) if args.pop("clean") else generate(**args))
    except FileExistsError:
        parser.error("预览已存在，请用 --refresh 保留互动并更新")
    except PreviewInUse as exc:
        parser.error(str(exc))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error, RecursionError):
        parser.error("操作失败，请核对预览目录、配置、当前绑定、年份与只读数据源")


if __name__ == "__main__":
    main()

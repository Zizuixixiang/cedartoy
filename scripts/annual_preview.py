"""Build, refresh or remove the isolated binding-scoped preview. Never run the annual publisher."""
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


def _profiles(accounts, ids, now, completed, end):
    # Rank the whole current roster, project personal fields only for the locked list.
    with closing(stats.read_only(accounts)) as db:
        db.execute("BEGIN")
        soup = job.annual_records.soup_snapshot(db, 2026, end, ids)
        rows = db.execute("""
            WITH ranks AS (
                SELECT id,row_number() OVER (ORDER BY created_at,id) AS overall,
                    row_number() OVER (PARTITION BY is_ai ORDER BY created_at,id) AS category
                FROM toy_users WHERE deleted_at IS NULL AND is_ai IN (0,1) AND created_at<=?
            )
            SELECT u.id,u.is_ai,u.username,u.avatar_type,u.avatar_value,u.created_at,r.overall,r.category
            FROM ranks r JOIN toy_users u ON u.id=r.id WHERE r.id IN (SELECT value FROM json_each(?))
        """, (now.strftime("%Y-%m-%d %H:%M:%S"), json.dumps(ids)))
        profiles = {row[0]: job._profile(*row, now.date()+timedelta(days=1), completed, soup) for row in rows}
        if len(profiles) != len(ids):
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


def _verify(data, accounts, expand):
    with closing(stats.read_only(accounts)) as db:
        active = preview.active_bindings(db, data["allow"]["human_id"])
        for row in data["bindings"]:
            if active.get(row["ai_id"]) != preview.binding(row):
                raise ValueError("绑定已变化")
        if expand and len(active) != len(data["bindings"]):
            raise ValueError("扩展期间绑定已变化")
    if preview.config() != data["allow"] or annual.datetime.now(stats.BJ).year != 2026:
        raise ValueError("预览配置或年份已变化")


def _publish(data, accounts, previous, expand):
    target = preview.ROOT/preview.FILE
    with preview.directory(exclusive=True):
        if previous is not None:
            # Keep the same SQLite file, pair and AEAD context. No entry or key access.
            with closing(_existing(target)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                old = preview._read(db, data["allow"])
                if old != previous:
                    raise ValueError("预览已被其他任务刷新")
                if old["generated"] > data["generated"] or old["as_of"] > data["as_of"]:
                    raise ValueError("拒绝回退预览")
                db.execute("UPDATE snapshot SET payload=?,checksum=?", _encode(data))
                _verify(data, accounts, expand)
            return
        fd, name = tempfile.mkstemp(dir=preview.ROOT, prefix=".building-")
        os.close(fd)
        stage = Path(name)
        try:
            with closing(sqlite3.connect(stage)) as db, db:
                db.execute("CREATE TABLE snapshot(payload BLOB NOT NULL, checksum BLOB NOT NULL)")
                db.execute(annual.ENTRIES_SQL)
                db.execute("INSERT INTO snapshot VALUES(?,?)", _encode(data))
            _verify(data, accounts, expand)
            # Publish atomically without replacing a live exchange.
            os.link(stage, target)
        finally:
            stage.unlink()


def generate(accounts, sessions, statistics, key_file, *, duel=None, tarot=None, refresh=False,
             expand_bindings=False, soup_days=None, kline_runtime=None, kline_review=False):
    if kline_review and kline_runtime is not None:
        raise ValueError("茶话会正式与私测来源不可混用")
    now = annual.datetime.now(stats.BJ)
    if now.year != 2026:
        raise ValueError("仅限北京时间 2026 年生成预览")
    if expand_bindings and not refresh:
        raise ValueError("仅允许显式刷新时扩展绑定")
    previous = None
    with preview.directory():
        allow = preview.config()
        target = preview.ROOT/preview.FILE
        if refresh:
            with closing(_existing(target)) as db:
                previous = preview._read(db, allow)
        elif target.exists():
            raise FileExistsError("预览已存在")
    human = allow["human_id"]
    with closing(stats.read_only(accounts)) as db:
        active = preview.active_bindings(db, human)
    # The old config remains the private anchor. A normal refresh never admits
    # a new binding, even when the very same AI was unbound and then rebound.
    prior = previous["bindings"] if previous else [allow]
    retained = {row["ai_id"]: row for row in prior
                if active.get(row["ai_id"]) == preview.binding(row)}
    if not retained:
        raise ValueError("没有仍然有效的原绑定")
    links = []
    for ai in (active if expand_bindings else retained):
        handle = retained.get(ai, {}).get("pair") or "preview-"+secrets.token_urlsafe(18)
        links.append(dict(active[ai], pair=handle))
    roster = [(human, 0)] + [(row["ai_id"], 1) for row in links]
    ids = [uid for uid, _ in roster]
    start = stats.midnight(date(2026, 1, 1))
    with closing(stats.read_only(statistics)) as src:
        src.execute("BEGIN")
        end = stats.checkpoint(src)
        # Day buckets cannot be sliced within a day. Never use a future checkpoint.
        if not end or not start < end <= now.timestamp():
            raise ValueError("统计采集时间无效")
        key = load_key(key_file)
        result = job._activity(src, key, roster, start, end, accounts=accounts)
        if result is None:
            raise ValueError("暂无可用统计覆盖")
    with closing(stats.read_only(sessions)) as src:
        completed = job._completed(src, start, end, ids)
    profiles = _profiles(accounts, ids, now, completed, end)
    reports = job.build_reports(result, roster, start, end, accounts, sessions, duel, tarot, profiles,
                                soup_days=soup_days, key=key, kline_runtime=kline_runtime,
                                kline_review=kline_review)
    as_of = datetime.fromtimestamp(end, stats.BJ).strftime("%Y-%m-%d %H:%M:%S")
    data = dict(allow=allow, generated=now.timestamp(), roster_date=str(now.date()), as_of=as_of,
                human=dict(profile=profiles[human], **reports[human]), bindings=links)
    for row in links:
        uid = row["ai_id"]
        row["ai"] = dict(profile=profiles[uid], **reports[uid])
    _publish(data, accounts, previous, expand_bindings)
    return f"已生成 1 位人类、{len(links)} 台小机的预览，足迹截至北京时间 "+as_of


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
    parser.add_argument("--kline-review", action="store_true", help="仅预览，复核茶话会私测白名单后读取隔离库")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--clean", action="store_true", help="清除空预览，保留配置")
    mode.add_argument("--refresh", action="store_true", help="刷新同一绑定的快照，保留互动")
    parser.add_argument("--expand-bindings", action="store_true", help="仅配合 --refresh，锁定该人类当前的所有有效绑定")
    parser.add_argument("--discard-interactions", action="store_true", help="确认清除所有试用互动，仅配合 --clean")
    args = vars(parser.parse_args())
    if args["expand_bindings"] and not args["refresh"]:
        parser.error("--expand-bindings 只能配合 --refresh")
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

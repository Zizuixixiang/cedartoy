"""Build or remove the isolated two-account preview. Never run the annual publisher."""
import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile

from cedar_backend import annual, annual_preview as preview, operations_statistics as stats
from scripts import annual_reports as job
from scripts.operations_statistics import load_key


def _profiles(accounts, allow, now, completed):
    # Rank the whole current roster, project personal fields only for the two owners.
    with closing(stats.read_only(accounts)) as db:
        db.execute("BEGIN")
        preview.check_binding(db, allow)
        rows = db.execute("""
            WITH ranks AS (
                SELECT id,row_number() OVER (ORDER BY created_at,id) AS overall,
                    row_number() OVER (PARTITION BY is_ai ORDER BY created_at,id) AS category
                FROM toy_users WHERE deleted_at IS NULL AND is_ai IN (0,1) AND created_at<=?
            )
            SELECT u.id,u.is_ai,u.username,u.avatar_type,u.avatar_value,u.created_at,r.overall,r.category
            FROM ranks r JOIN toy_users u ON u.id=r.id WHERE r.id IN (?,?)
        """, (now.strftime("%Y-%m-%d %H:%M:%S"), allow["human_id"], allow["ai_id"]))
        profiles = {row[0]: job._profile(*row, now.date()+timedelta(days=1), completed) for row in rows}
        if len(profiles) != 2:
            raise ValueError("预览账号不在册")
        return profiles


def _publish(data, accounts):
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
    target = preview.ROOT/preview.FILE
    with preview.directory(exclusive=True):
        fd, name = tempfile.mkstemp(dir=preview.ROOT, prefix=".building-")
        os.close(fd)
        stage = Path(name)
        try:
            with closing(sqlite3.connect(stage)) as db, db:
                db.execute("CREATE TABLE snapshot(payload BLOB NOT NULL, checksum BLOB NOT NULL)")
                db.execute(annual.ENTRIES_SQL)
                db.execute("INSERT INTO snapshot VALUES(?,?)", (payload, hashlib.sha256(payload).digest()))
            with closing(stats.read_only(accounts)) as db:
                preview.check_binding(db, data["allow"])
            if preview.config() != data["allow"] or annual.datetime.now(stats.BJ).year != 2026:
                raise ValueError("预览配置或年份已变化")
            # Publish atomically without replacing a live exchange.
            os.link(stage, target)
        finally:
            stage.unlink()


def generate(accounts, sessions, statistics, key_file, *, duel=None, tarot=None):
    now = annual.datetime.now(stats.BJ)
    if now.year != 2026:
        raise ValueError("仅限北京时间 2026 年生成预览")
    with preview.directory():
        allow = preview.config()
        if (preview.ROOT/preview.FILE).exists():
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
    profiles = _profiles(accounts, allow, now, completed)
    reports = job.build_reports(result, roster, start, end, accounts, sessions, duel, tarot)
    as_of = datetime.fromtimestamp(end, stats.BJ).strftime("%Y-%m-%d %H:%M:%S")
    data = dict(allow=allow, generated=now.timestamp(), roster_date=str(now.date()), as_of=as_of,
                pair="preview-"+secrets.token_urlsafe(18), available=all(r["games"] for r in reports.values()))
    for uid, ai in roster:
        data["ai" if ai else "human"] = dict(profile=profiles[uid], **reports[uid])
    _publish(data, accounts)
    return "已生成两份预览，足迹截至北京时间 "+as_of


def clean():
    with preview.directory(exclusive=True):
        for suffix in ("", "-journal", "-wal", "-shm"):
            (preview.ROOT/(preview.FILE+suffix)).unlink(missing_ok=True)
    return "已清理预览快照和互动，保留 allow.json"


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    job.add_sources(parser)
    parser.add_argument("--clean", action="store_true", help="清除快照和试用互动，保留配置")
    args = vars(parser.parse_args())
    try:
        print(clean() if args.pop("clean") else generate(**args))
    except FileExistsError:
        parser.error("预览已存在，如需重建请先用 --clean 清除试用互动")
    except (OSError, ValueError, sqlite3.Error, RecursionError):
        parser.error("操作失败，请核对预览目录、配置、当前绑定、年份与只读数据源")


if __name__ == "__main__":
    main()

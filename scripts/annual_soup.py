"""Extract only verified 2026 soup play dates from offline SQLite backups."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date
import hmac
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

from cedar_backend import operations_statistics as stats
from scripts import annual_records
from scripts.operations_statistics import load_key

DEFAULT = Path("/var/lib/cedartoy-annual/soup-2026.json")
START, END = (stats.midnight(date(y, 1, 1)) for y in (2026, 2027))


def _players(db, owners=None):
    # A platform ID alone cannot authenticate a historical game player.
    columns = annual_records._columns(db, "toy_users")
    clause = " AND u.deletion_requested_at_epoch IS NULL" if "deletion_requested_at_epoch" in columns else ""
    args = ()
    if owners is not None:
        clause += " AND u.id IN (SELECT value FROM json_each(?))"
        args = (json.dumps(list(owners)),)
    rows = db.execute("""SELECT p.id,u.id,u.is_ai,u.created_at,p.created_at
        FROM players p JOIN toy_users u ON u.id=p.user_id AND u.is_ai=p.is_ai
        WHERE p.is_guest=0 AND u.is_ai IN (0,1) AND u.deleted_at IS NULL""" + clause, args)
    for pid, uid, ai, joined, created in rows:
        if (type(uid) is int and uid > 0 and type(pid) is int and pid > 0
                and annual_records._instant(joined, naive_zone=stats.BJ) is not None
                and annual_records._instant(created, naive_zone=stats.BJ) is not None):
            yield pid, (uid, ai, joined, created)


def _token(key, digest, pid, player):
    uid, ai, joined, created = player
    owner = digest("ai" if ai else "human", uid)
    # Bind the pseudonym to both incarnations so a later reassignment cannot inherit days.
    context = json.dumps([pid, joined, created], separators=(",", ":")).encode()
    return hmac.digest(key, b"annual:soup:2026:player:"+owner+context, "sha256").hex()


def _mac(key, days):
    raw = json.dumps(days, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(key, b"annual:soup:2026:v1:"+raw, "sha256").hex()


def _private(folder):
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("补日目录须为独立私有目录（0700）")


def extract(accounts, snapshots, key_file, output):
    key = load_key(key_file)
    digest = stats.identity_digest(key)
    with closing(stats.read_only(accounts)) as current:
        players = dict(_players(current))
    days = defaultdict(int)
    for path in snapshots:
        # Only detached, consistent backups. Never create -shm or recover a journal.
        path = path.resolve(strict=True)
        if path.samefile(accounts) or any(Path(str(path)+s).exists() for s in ("-wal", "-journal")):
            raise ValueError("请指定独立的 SQLite 一致性备份")
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            if annual_records._columns(db, "settings") and not db.execute(
                    "SELECT 1 FROM settings WHERE key='timezone_utc_to_shanghai_20260602'").fetchone():
                raise ValueError("备份未确认完成北京时间迁移")
            matched = {pid: row for pid, row in _players(db) if players.get(pid) == row}
            owners = {row[0]: row[1] for row in matched.values()}
            for pid, uid, stamp, _, _ in annual_records.soup_events(db, owners, START, END):
                player = matched.get(pid)
                if not player or player[0] != uid:
                    continue
                if any(stamp < annual_records._instant(t, naive_zone=stats.BJ) for t in player[2:]):
                    continue
                days[_token(key, digest, pid, player)] |= 1 << ((int(stamp)-START)//stats.DAY)
    if not days:
        raise ValueError("没有可核验的游玩日")
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(output.parent)
    with tempfile.NamedTemporaryFile(dir=output.parent, mode="w") as stage:
        json.dump(dict(days=days, mac=_mac(key, days)), stage, separators=(",", ":"))
        stage.flush()
        os.fsync(stage.fileno())
        os.link(stage.name, output)  # never overwrite a source, key or existing export
    return len(days)


def merge(path, key, accounts, roster, end, masks):
    _private(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("补日文件权限无效")
        data = json.load(src)
    days = data["days"]
    if not hmac.compare_digest(data["mac"], _mac(key, days)):
        raise ValueError("补日文件已损坏或去重密钥不匹配")
    # A date alone cannot prove that an action preceded a partial-day checkpoint.
    window = (1 << ((min(end, END)-START)//stats.DAY))-1
    digest = stats.identity_digest(key)
    owners = dict(roster)
    with closing(stats.read_only(accounts)) as db:
        for pid, player in _players(db, owners):
            uid, ai = player[:2]
            bits = days.get(_token(key, digest, pid, player), 0) & window
            if bits and owners.get(uid) == ai:
                masks[uid]["turtle_soup"] |= bits
                masks[uid][stats.SITE] |= bits


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accounts", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--snapshot", dest="snapshots", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, default=DEFAULT)
    args = parser.parse_args()
    try:
        count = extract(**vars(args))
    except FileExistsError:
        parser.error("输出已存在，请使用新的私有路径")
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(f"已生成 2026 海龟汤补日集合，共 {count} 个玩家身份")


if __name__ == "__main__":
    main()

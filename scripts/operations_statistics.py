"""Seed, install and update the private operations dashboard store (from repo root)."""

import argparse
from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from cedar_backend import operations_statistics as stats

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def load_key(path, create=False):
    path = Path(path)
    if create and not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(os.urandom(32))
            f.flush()
            os.fsync(f.fileno())
    if path.stat().st_mode & 0o077:
        raise ValueError("去重密钥必须仅限属主访问")
    key = path.read_bytes()
    if len(key) != 32:
        raise ValueError("去重密钥长度无效")
    return key


def connect_target(path, key, *, create=False):
    path = Path(path)
    if create and not path.exists():
        os.close(os.open(path, os.O_EXCL | os.O_CREAT | os.O_RDWR, 0o600))
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=10)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='statistics_format'").fetchone():
            if not create or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("目标数据库不是已初始化的专用统计库")
        with db:
            db.execute("BEGIN IMMEDIATE")
            stats.initialize(db, key)
        return db
    except BaseException:
        db.close()
        raise


def from_bj(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=stats.BJ)
    return int(dt.timestamp())


def seed(args):
    key = load_key(args.key_file, create=True)
    with closing(stats.read_only(args.archive_db)) as old, closing(stats.read_only(args.live_db)) as live:
        old.execute("BEGIN")
        live.execute("BEGIN")
        first, last = old.execute(
            "SELECT MIN(occurred_at),MAX(occurred_at) FROM game_activity_events"
        ).fetchone()
        live_first, live_last = live.execute(
            "SELECT MIN(occurred_at),MAX(occurred_at) FROM game_activity_events"
        ).fetchone()
        start, end = int(first), from_bj(args.until)
        cut = stats.floor_time(last, stats.DAY) if args.cutover is None else from_bj(args.cutover)
        if not (start < cut <= last and live_first <= cut < end <= live_last):
            raise ValueError("两个快照未覆盖指定交界与截止时间")
        with closing(connect_target(args.db, key, create=True)) as db:
            # Refuse to resume an unrelated rollout into this seed file.
            manifest = (start, cut, end, args.archive_name)
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS seed_plan (start INTEGER,cut INTEGER,end INTEGER,archive_name TEXT)"
                )
                plans = db.execute("SELECT * FROM seed_plan").fetchall()
                if not plans:
                    if stats.checkpoint(db) is not None:
                        raise ValueError("目标库已有其他采集历史")
                    db.execute("INSERT INTO seed_plan VALUES (?,?,?,?)", manifest)
                elif plans != [manifest] or (stats.checkpoint(db) or start) > end:
                    raise ValueError("种子计划不匹配")
            for source, left, right, label in [
                (old, start, cut, args.archive_name),
                (live, cut, end, "sessions.db"),
            ]:
                stats.append_activity(
                    db,
                    source,
                    left,
                    right,
                    label,
                    key,
                    minute_since=stats.floor_time(end, stats.DAY) - 2 * stats.DAY,
                )
            # Independent reconciliation on two SQLite snapshots, without reading
            # any activity payload into the certificate or copying identity IDs.
            with closing(sqlite3.connect(":memory:", uri=True)) as verify:
                for alias, path in [("a", args.archive_db), ("b", args.live_db)]:
                    verify.execute(f"ATTACH ? AS {alias}", (path.resolve().as_uri() + "?mode=ro",))
                expected = verify.execute(
                    """SELECT COUNT(*),
                    COUNT(DISTINCT CASE WHEN identity_type='human' THEN identity_id END),
                    COUNT(DISTINCT CASE WHEN identity_type='ai' THEN identity_id END) FROM (
                    SELECT identity_type,identity_id FROM a.game_activity_events WHERE occurred_at>=? AND occurred_at<?
                    AND game<>'' AND identity_type IN ('human','ai')
                    UNION ALL SELECT identity_type,identity_id FROM b.game_activity_events WHERE occurred_at>=? AND occurred_at<?
                      AND game<>'' AND identity_type IN ('human','ai'))
                    """,
                    (start, cut, cut, end),
                ).fetchone()
            a, b, *_ = stats._window(db, start, end)
            actual = stats._summaries(db, a, b, stats.SITE)[stats.SITE]
            if expected != (actual.ops, len(actual.humans), len(actual.ais)):
                raise ValueError("种子与原始快照独立核算不符")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("统计库完整性校验失败")
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS seed_verified (start INTEGER PRIMARY KEY,end INTEGER,ops INTEGER,humans INTEGER,ais INTEGER)"
                )
                db.execute(
                    "INSERT OR REPLACE INTO seed_verified VALUES (?,?,?,?,?)", (start, end, *expected)
                )
            print(
                f"{stats._stamp(start)} — {stats._stamp(end)} (不含), 操作 {expected[0]}, 人类 {expected[1]}, 小机 {expected[2]}"
            )


def install(args):
    """Publish a verified seed without clobbering an existing statistics DB."""
    key = load_key(args.key_file)
    with closing(stats.read_only(args.seed)) as src:
        cert = src.execute("SELECT * FROM seed_verified").fetchall()
        if len(cert) != 1 or src.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("种子未通过验证")
        if args.db.exists():
            with closing(connect_target(args.db, key)) as dest:
                if dest.execute("SELECT * FROM seed_verified").fetchall() != cert:
                    raise ValueError("目标库属于另一批统计，已保留")
            return
        with tempfile.NamedTemporaryFile(dir=args.db.parent, prefix=".stats-install-") as temp:
            with closing(sqlite3.connect(temp.name)) as dest:
                src.backup(dest)
            with closing(connect_target(temp.name, key)):
                pass
            os.link(temp.name, args.db)


def update(args):
    from cedar_backend import statistics_games, statistics_tech

    key = load_key(args.key_file)
    now = int(time.time())
    end = stats.floor_time(now - 120, 60)
    failures = []
    with closing(connect_target(args.db, key)) as db:
        db.execute("PRAGMA journal_mode=WAL")

        def activity():
            with closing(stats.read_only(args.sessions)) as src:
                src.execute("BEGIN")
                earliest = src.execute("SELECT MIN(occurred_at) FROM game_activity_events").fetchone()[0]
                last = stats.checkpoint(db)
                if earliest is None and last is None:
                    return
                # If retention overtook the checkpoint, leave an explicit hole.
                safe = int(earliest) if earliest is not None else end
                start = safe if last is None else last
                if last is not None and last < end - 60 * stats.DAY and safe > last:
                    start = safe
                stats.append_activity(
                    db, src, start, end, "sessions.db", key, minute_since=end - 3 * stats.DAY
                )
            with db:
                db.execute(
                    "DELETE FROM activity_buckets WHERE grain='minute' AND stamp<?",
                    (stats.floor_time(end - 3 * stats.DAY, stats.DAY),),
                )

        def accounts():
            from cedar_backend.public_stats import _activity_catalog

            # The shared catalog already includes homepage, MCP-only entries,
            # enabled scales and DeepTalk packs. Do not boot the server/engines.
            catalog = _activity_catalog(
                index_path=ROOT / "index.html", ritual_display_name="塔罗", identity_games=frozenset()
            )
            games = {entry["game"] for entry in catalog} - {"attribute", "deeptalk"}
            with closing(stats.read_only(args.accounts)) as src, db:
                src.execute("BEGIN")
                stats.collect_accounts(db, src, now, len(games))

        for name, collect in (
            ("activity", activity),
            ("accounts", accounts),
            (
                "games",
                lambda: statistics_games.collect(
                    db, soup_path=args.accounts, sessions_path=args.sessions, duel_path=args.duel
                ),
            ),
            ("tech", lambda: statistics_tech.collect(db)),
        ):
            try:
                errors = collect()
                db.commit()
                if errors:
                    print(f"{name} 部分来源未就绪：" + "、".join(sorted(errors)), flush=True)
                    failures.append(name)
            except Exception as exc:
                db.rollback()
                print(f"{name} 采集失败 ({type(exc).__name__})", flush=True)
                failures.append(name)
            col = "last_failure" if name in failures else "last_success"
            with db:
                db.execute(
                    f"INSERT INTO collector_health(module,{col}) VALUES (?,?) ON CONFLICT(module) DO UPDATE SET {col}=excluded.{col}",
                    (name, now),
                )
    if failures:
        raise SystemExit(1)


def repair(args):
    """Fill only missing intervals from a verified consistent raw snapshot."""
    start, end = from_bj(args.start), from_bj(args.until)
    key = load_key(args.key_file)
    with closing(stats.read_only(args.source_db)) as src, closing(connect_target(args.db, key)) as dest:
        src.execute("BEGIN")
        earliest, latest = src.execute(
            "SELECT MIN(occurred_at),MAX(occurred_at) FROM game_activity_events"
        ).fetchone()
        if earliest is None or not (int(earliest) <= start < end <= latest):
            raise ValueError("所选范围超出可验证快照时间")
        recent = max(stats.checkpoint(dest) or end, end) - 3 * stats.DAY
        stats.append_activity(dest, src, start, end, args.source_name, key, minute_since=recent)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for command in ("seed", "install", "init", "update", "repair"):
        p = subs.add_parser(command)
        p.add_argument(
            "--db",
            type=Path,
            required=command == "seed",
            default=Path(os.getenv("STATISTICS_DB", DATA / "statistics.db")),
        )
        p.add_argument(
            "--key-file", type=Path, required=command == "seed", default=DATA / ".statistics-key"
        )
        if command == "seed":
            p.add_argument("--archive-db", type=Path, required=True)
            p.add_argument("--archive-name", required=True)
            p.add_argument("--live-db", type=Path, required=True)
            p.add_argument("--until", required=True)
            p.add_argument("--cutover")
        if command == "repair":
            p.add_argument("--source-db", type=Path, required=True)
            p.add_argument("--source-name", required=True)
            p.add_argument("--start", required=True)
            p.add_argument("--until", required=True)
        if command == "install":
            p.add_argument("--seed", type=Path, required=True)
        if command == "update":
            p.add_argument(
                "--sessions", type=Path, default=Path(os.getenv("SESSIONS_DB", DATA / "sessions.db"))
            )
            p.add_argument(
                "--accounts",
                type=Path,
                default=Path(os.getenv("TURTLE_SOUP_DB", ROOT / "turtle-soup/backend/turtle_soup.db")),
            )
            p.add_argument(
                "--duel",
                type=Path,
                default=Path(os.getenv("DUEL_DB_PATH", ROOT / "vendor/duel/data/duel.db")),
            )
    args = parser.parse_args()
    if args.command == "init":
        with closing(connect_target(args.db, load_key(args.key_file, create=True), create=True)):
            pass
    else:
        {"seed": seed, "install": install, "update": update, "repair": repair}[args.command](args)


if __name__ == "__main__":
    main()

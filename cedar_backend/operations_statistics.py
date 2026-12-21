"""Durable operations aggregates. All calendar boundaries use Asia/Shanghai (UTC+8)."""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from functools import lru_cache
import logging
from pathlib import Path

BJ = timezone(timedelta(hours=8))
DAY = 86400
VERSION = 1
STEPS = {"minute": 60, "hour": 3600, "day": DAY}
SITE = ""  # reserved aggregate across all games


def read_only(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    db.execute("PRAGMA query_only=ON")
    return db


def floor_time(t, step):
    return ((int(t) + 28800) // step) * step - 28800


def midnight(d):
    return int(datetime.combine(d, datetime.min.time(), BJ).timestamp())


def local_date(t):
    return datetime.fromtimestamp(t, BJ).date()


def month_start(t):
    return midnight(local_date(t).replace(day=1))


def next_month(t):
    return month_start(month_start(t) + 32 * DAY)


def initialize(db, key):
    # DDL and key check share the caller's transaction.
    db.execute(
        "CREATE TABLE IF NOT EXISTS statistics_format (version INTEGER PRIMARY KEY, key_tag TEXT NOT NULL)"
    )
    tag = hmac.digest(key, b"cedartoy:statistics:v1", "sha256").hex()
    db.execute(
        "INSERT INTO statistics_format SELECT ?,? WHERE NOT EXISTS(SELECT 1 FROM statistics_format)",
        (VERSION, tag),
    )
    if db.execute("SELECT version,key_tag FROM statistics_format").fetchall() != [(VERSION, tag)]:
        raise ValueError("统计库版本或去重密钥不匹配")
    db.execute(
        """CREATE TABLE IF NOT EXISTS activity_buckets (
        grain TEXT, game TEXT, stamp INTEGER, ops INTEGER NOT NULL, humans INTEGER NOT NULL,
        ais INTEGER NOT NULL, human_set BLOB NOT NULL, ai_set BLOB NOT NULL,
        PRIMARY KEY(grain,game,stamp)) WITHOUT ROWID"""
    )
    db.execute(
        """CREATE INDEX IF NOT EXISTS ix_activity_peak ON activity_buckets(humans+ais DESC,stamp)
                  WHERE grain='day' AND game=''"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS ix_activity_stamp ON activity_buckets(grain,stamp,game)")
    db.execute(
        """CREATE TABLE IF NOT EXISTS activity_coverage (
        start INTEGER PRIMARY KEY, end INTEGER NOT NULL CHECK(end>start), source TEXT NOT NULL, version INTEGER NOT NULL)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS activity_retention (
        day INTEGER, lag INTEGER, returned INTEGER, eligible INTEGER, human_returned INTEGER, human_eligible INTEGER, PRIMARY KEY(day,lag)) WITHOUT ROWID"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS account_samples (
        slot INTEGER PRIMARY KEY, sampled INTEGER, registered INTEGER, existing INTEGER, humans INTEGER,
        ais INTEGER, bindings INTEGER, bound_humans INTEGER, bound_ais INTEGER, games INTEGER)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS registrations (
        day INTEGER PRIMARY KEY, humans INTEGER, ais INTEGER)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS registration_minutes (
        stamp INTEGER PRIMARY KEY, humans INTEGER, ais INTEGER)"""
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS registration_cursor (singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_id INTEGER)"
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS collector_health (
        module TEXT PRIMARY KEY, last_success INTEGER, last_failure INTEGER) WITHOUT ROWID"""
    )


def members(blob):
    return {blob[i : i + 32] for i in range(0, len(blob), 32)}


def pack(users):
    return b"".join(sorted(users))


def identity_digest(key):
    @lru_cache(maxsize=32768)
    def digest(kind, uid):
        return hmac.digest(key, (kind + ":" + str(uid)).encode(), "sha256")

    return digest


class Bucket:
    def __init__(self):
        self.ops = 0
        self.humans = set()
        self.ais = set()

    def merge(self, ops, human_set, ai_set):
        self.ops += ops
        self.humans.update(human_set)
        self.ais.update(ai_set)


def _save_buckets(db, buckets):
    for (grain, game, stamp), b in buckets.items():
        previous = db.execute(
            """SELECT ops,human_set,ai_set FROM activity_buckets
            WHERE grain=? AND game=? AND stamp=?""",
            (grain, game, stamp),
        ).fetchone()
        if previous:
            b.merge(previous[0], members(previous[1]), members(previous[2]))
        db.execute(
            "INSERT OR REPLACE INTO activity_buckets VALUES (?,?,?,?,?,?,?,?)",
            (grain, game, stamp, b.ops, len(b.humans), len(b.ais), pack(b.humans), pack(b.ais)),
        )


def checkpoint(db):
    return db.execute("SELECT MAX(end) FROM activity_coverage").fetchone()[0]


def _full_day(db, day):
    return (
        db.execute(
            """SELECT SUM(MIN(end,?)-MAX(start,?)) FROM activity_coverage
        WHERE end>? AND start<?""",
            (day + DAY, day, day, day + DAY),
        ).fetchone()[0]
        == DAY
    )


def _update_retention(db, first, end):
    # Include the preceding date when an interval begins at midnight.
    for day in range(floor_time(first, DAY) - DAY, floor_time(end, DAY) + 1, DAY):
        for lag in (1, 7):
            for cohort in (day, day - lag * DAY):
                later = cohort + lag * DAY
                if not (_full_day(db, cohort) and _full_day(db, later)):
                    continue
                pair = []
                for stamp in (cohort, later):
                    row = db.execute(
                        """SELECT human_set,ai_set FROM activity_buckets
                                  WHERE grain='day' AND game='' AND stamp=?""",
                        (stamp,),
                    ).fetchone()
                    pair.append((members(row[0]), members(row[1])) if row else (set(), set()))
                h0, a0 = pair[0]
                h1, a1 = pair[1]
                h = len(h0 & h1)
                db.execute(
                    "INSERT OR REPLACE INTO activity_retention VALUES (?,?,?,?,?,?)",
                    (cohort, lag, h + len(a0 & a1), len(h0) + len(a0), h, len(h0)),
                )


def append_activity(db, source, start, end, name, key, *, minute_since):
    """Append non-overlapping segments. Each chunk and its checkpoint commit together."""
    digest = identity_digest(key)
    while start < end:
        stop = min(end, floor_time(start, 21600) + 21600)
        with db:
            db.execute("BEGIN IMMEDIATE")
            covered = db.execute(
                """SELECT start,end FROM activity_coverage
                WHERE end>? AND start<? ORDER BY start LIMIT 1""",
                (start, stop),
            ).fetchone()
            if covered:
                if covered[0] <= start:
                    start = covered[1]
                    continue
                stop = covered[0]
            groups = defaultdict(Bucket)
            for stamp, game, kind, uid, n in source.execute(
                """
                SELECT CAST(occurred_at/60 AS INTEGER)*60, game, identity_type, identity_id, COUNT(*)
                FROM game_activity_events WHERE occurred_at>=? AND occurred_at<?
                  AND identity_type IN ('human','ai') AND game<>''
                GROUP BY 1,2,3,4""",
                (start, stop),
            ):
                group = groups[stamp, game]
                group.ops += n
                (group.humans if kind == "human" else group.ais).add(digest(kind, uid))
            buckets = defaultdict(Bucket)
            for (stamp, game), group in groups.items():
                bins = [
                    ("hour", floor_time(stamp, 3600)),
                    ("day", floor_time(stamp, DAY)),
                    ("month", month_start(stamp)),
                ]
                if stamp >= minute_since:
                    bins.append(("minute", stamp))
                for grain, bucket_start in bins:
                    for name_game in (game, SITE):
                        buckets[grain, name_game, bucket_start].merge(group.ops, group.humans, group.ais)
            _save_buckets(db, buckets)
            changed = db.execute(
                "UPDATE activity_coverage SET end=? WHERE end=? AND source=? AND version=?",
                (stop, start, name, VERSION),
            ).rowcount
            if not changed:
                db.execute("INSERT INTO activity_coverage VALUES (?,?,?,?)", (start, stop, name, VERSION))
            _update_retention(db, start, stop)
        start = stop


def collect_accounts(db, accounts, now, catalog_count):
    """Observe a consistent snapshot. Registration cohorts survive subsequent anonymization."""
    # toy_users.id is AUTOINCREMENT. Only a high-water mark and calendar counts
    # survive collection; no registration identity or cohort roster is stored.
    cursor = db.execute("SELECT last_id FROM registration_cursor").fetchone()
    first_id = cursor[0] if cursor else 0
    last_id = accounts.execute("SELECT COALESCE(MAX(id),0) FROM toy_users").fetchone()[0]
    for stamp, humans, ais in accounts.execute(
        """
            SELECT CAST(strftime('%s',created_at,'-8 hours') AS INTEGER)/60*60, SUM(is_ai=0), SUM(is_ai=1)
            FROM toy_users WHERE id>? AND created_at IS NOT NULL GROUP BY 1""",
        (first_id,),
    ):
        if stamp is None:
            continue
        for table, column, slot in (
            ("registration_minutes", "stamp", stamp),
            ("registrations", "day", floor_time(stamp, DAY)),
        ):
            db.execute(
                f"""INSERT INTO {table} VALUES (?,?,?) ON CONFLICT({column})
                DO UPDATE SET humans=humans+excluded.humans, ais=ais+excluded.ais""",
                (slot, humans, ais),
            )
    db.execute("INSERT OR REPLACE INTO registration_cursor VALUES (1,?)", (max(last_id, first_id),))
    physical, h, ai = accounts.execute(
        """SELECT COUNT(*), COUNT(CASE WHEN deleted_at IS NULL AND is_ai=0 THEN 1 END),
                  COUNT(CASE WHEN deleted_at IS NULL AND is_ai=1 THEN 1 END) FROM toy_users"""
    ).fetchone()
    # Final cleanup clears user_id to 0, but commits exactly one completed job
    # together with deleting the account. COUNT(DISTINCT user_id) would lose them.
    completed = accounts.execute(
        "SELECT COUNT(*) FROM account_deletion_jobs WHERE status='complete'"
    ).fetchone()[0]
    bindings = accounts.execute(
        """SELECT COUNT(*), COUNT(DISTINCT b.human_user_id), COUNT(DISTINCT b.ai_user_id)
        FROM user_bindings b JOIN toy_users h ON h.id=b.human_user_id AND h.deleted_at IS NULL AND h.is_ai=0
        JOIN toy_users a ON a.id=b.ai_user_id AND a.deleted_at IS NULL AND a.is_ai=1"""
    ).fetchone()
    db.execute(
        "INSERT OR REPLACE INTO account_samples VALUES (?,?,?,?,?,?,?,?,?,?)",
        (floor_time(now, 3600), now, physical + completed, h + ai, h, ai, *bindings, catalog_count),
    )


def _chunks(start, end):
    """Cover [start,end) with disjoint month/day/hour/minute rollups."""
    while start < end:
        for grain, stop in (
            ("month", next_month(start)),
            ("day", floor_time(start, DAY) + DAY),
            ("hour", floor_time(start, 3600) + 3600),
            ("minute", start + 60),
        ):
            aligned = (
                month_start(start) == start
                if grain == "month"
                else floor_time(start, STEPS[grain]) == start
            )
            if aligned and stop <= end:
                break
        yield grain, start
        start = stop


def _summaries(db, start, end, game):
    # One indexed range per contiguous run of the same grain.
    result = defaultdict(Bucket)
    for grain, run in groupby(_chunks(start, end), key=lambda item: item[0]):
        stamps = [stamp for _, stamp in run]
        predicate = "game <> ''" if game is None else "game=?"
        args = () if game is None else (game,)
        for gid, ops, h, a in db.execute(
            f"""SELECT game,ops,human_set,ai_set FROM activity_buckets
                  WHERE grain=? AND stamp BETWEEN ? AND ? AND {predicate}""",
            (grain, stamps[0], stamps[-1], *args),
        ):
            result[gid].merge(ops, members(h), members(a))
    return result


def _row(label, value, detail="", **extra):
    return dict(label=label, value=value, detail=detail, **extra)


def _window(db, start, end):
    if end <= start:
        return None
    spans = db.execute(
        "SELECT start,end FROM activity_coverage WHERE end>? AND start<? ORDER BY start", (start, end)
    ).fetchall()
    if not spans:
        return None
    left, right = max(start, spans[0][0]), min(end, spans[-1][1])
    # A partial first calendar day still has a valid full-day aggregate of all
    # observed events. The same applies to the last, still accumulating day.
    a = (
        floor_time(left, DAY)
        if left == spans[0][0]
        and left == db.execute("SELECT MIN(start) FROM activity_coverage").fetchone()[0]
        else floor_time(left, 60)
    )
    b = floor_time(right, DAY) + DAY if right == checkpoint(db) else floor_time(right, 60)
    return a, b, left, right, spans


def _trend(db, start, end, game, monthly):
    rows = []
    cur = month_start(start) if monthly else floor_time(start, DAY)
    while cur < end:
        stop = next_month(cur) if monthly else cur + DAY
        lo, hi = max(start, cur), min(end, stop)
        if lo == cur and hi == stop:
            data = db.execute(
                "SELECT humans,ais,ops FROM activity_buckets WHERE grain=? AND game=? AND stamp=?",
                ("month" if monthly else "day", game, cur),
            ).fetchone() or (0, 0, 0)
        else:
            part = _summaries(db, lo, hi, game)[game]
            data = (len(part.humans), len(part.ais), part.ops)
        known = db.execute(
            "SELECT 1 FROM activity_coverage WHERE start<? AND end>? LIMIT 1", (hi, lo)
        ).fetchone()
        if known:
            rows.append(
                dict(
                    date=local_date(cur).isoformat()[: 7 if monthly else 10],
                    human=data[0],
                    ai=data[1],
                    operations=data[2],
                )
            )
        cur = stop
    return rows


def _stamp(ts):
    return datetime.fromtimestamp(ts, BJ).strftime("%Y-%m-%d %H:%M")


def _active_row(db, label, start, end, game):
    w = _window(db, start, end)
    if w is None:
        return _row(label, None, "尚无采集记录")
    users = _summaries(db, *w[:2], game)[game]
    return _row(
        label,
        len(users.humans) + len(users.ais),
        f"人类 {len(users.humans):,} · 小机 {len(users.ais):,}，截至 {_stamp(w[3])}",
    )


def _health(db, result, modules):
    warnings = []
    for module, label in modules.items():
        state = db.execute(
            "SELECT last_failure,last_success FROM collector_health WHERE module=?", (module,)
        ).fetchone()
        if state and state[0] is not None and (state[1] is None or state[0] >= state[1]):
            warnings.append(f"{label}最近一次采集未完整完成（{_stamp(state[0])}）")
    if warnings:
        result["coverage"] += " " + "；".join(warnings) + "。"
    return result


def report(path, section, start, end, game=None, granularity=None):
    with closing(read_only(path)) as db:
        db.execute("BEGIN")
        version = db.execute("SELECT version FROM statistics_format").fetchone()
        if not version or version[0] != VERSION:
            raise ValueError("统计库版本不匹配")
        start, end = floor_time(start, 60), floor_time(end, 60)
        result = dict(rows=[], trend=[], games=[], coverage="")
        if section == "tech":
            from . import statistics_tech

            result["rows"] = statistics_tech.report(db, start, end)
            return _health(db, result, {"tech": "技术监控"})
        if section not in ("overview", "games"):
            raise ValueError("未知统计分区")
        w = _window(db, start, end)
        rows = result["rows"]
        target = game if section == "games" and game else SITE
        first_game = None
        if game:
            first_game = db.execute(
                """SELECT MIN(stamp) FROM activity_buckets
                WHERE grain='hour' AND game=?""",
                (game,),
            ).fetchone()[0]
            if first_game is None or first_game >= end:
                w = None
        observed_start = w[2] if w else end
        if section == "overview":
            reg_start = db.execute("SELECT MIN(day) FROM registrations").fetchone()[0]
            if reg_start is not None:
                observed_start = min(observed_start, max(start, reg_start))
        monthly = granularity == "month" or (granularity is None and end - observed_start > 120 * DAY)
        if w:
            a, b, left, right, spans = w
            text = f"有效操作已覆盖 {_stamp(left)} 至 {_stamp(right)}（北京时间）"
            gaps = [
                (_stamp(before[1]), _stamp(after[0]))
                for before, after in zip(spans, spans[1:])
                if before[1] < after[0]
            ]
            if gaps:
                text += "；缺失 " + "、".join(x + " 至 " + y for x, y in gaps)
            result["coverage"] = text + "。仅含已接入的认证游戏操作；游客、围观及未接入的独立入口不计。"
            if first_game is not None and first_game > left:
                result["coverage"] += f" 此游戏最早可核实活动在 {_stamp(first_game)} 所在小时。"

            if game == "turtle_soup":
                result["coverage"] += " 海龟汤人类端自业务采集升级后计入。"

            active = _summaries(db, a, b, target)[target]
            rows.extend(
                [
                    _row(
                        "区间活跃账号",
                        len(active.humans) + len(active.ais),
                        f"人类 {len(active.humans):,} · 小机 {len(active.ais):,}",
                        key="active",
                    ),
                    _row("区间有效游戏操作", active.ops, key="operations"),
                ]
            )
            if section == "overview" or game:
                result["trend"] = _trend(db, max(a, first_game or a), b, target, monthly)
            if section == "games" and not game:
                games = _summaries(db, a, b, None)
                result["games"] = sorted(
                    (
                        dict(game=g, human=len(v.humans), ai=len(v.ais), operations=v.ops)
                        for g, v in games.items()
                    ),
                    key=lambda r: -r["operations"],
                )
        else:
            result["coverage"] = "所选范围暂无有效操作采集数据"
            rows.extend(
                [_row("区间活跃账号", None, key="active"), _row("区间有效游戏操作", None, key="operations")]
            )
        if section == "overview":
            _overview(db, result, start, end, monthly)
        elif game:
            if w:
                last = w[3] - 1
                rows.extend(
                    [
                        _active_row(db, "期末日活", floor_time(last, DAY), w[3], game),
                        _active_row(db, "期末月活", month_start(last), w[3], game),
                    ]
                )
            if game in ("turtle_soup", "eco", "duel"):
                from . import statistics_games

                try:
                    rows.extend(statistics_games.report(db, start, end, game))
                except sqlite3.Error:
                    logging.getLogger(__name__).exception("Game operations aggregates unavailable")
                    rows.append(_row("专属统计", None, "游戏汇总暂不可用"))
                if game == "duel":
                    from .statistics_tech import wait_peak

                    rows.append(
                        _row(
                            "实际并发挂等峰值", wait_peak(db, start, end), "实际外部调用的挂等时间重叠峰值"
                        )
                    )
        return _health(
            db,
            result,
            (
                {"activity": "有效操作", "accounts": "账号"}
                if section == "overview"
                else {"activity": "有效操作", "games": "游戏指标"}
            ),
        )


def _registration_trend(db, result, start, end, sampled, monthly):
    first = db.execute("SELECT MIN(stamp) FROM registration_minutes").fetchone()[0]
    if first is None:
        return
    left, right = max(start, first), min(end, sampled + 1)
    points = {point["date"]: point for point in result["trend"]}
    while left < right:
        day = floor_time(left, DAY)
        boundary = next_month(left) if monthly else day + DAY
        stop = min(right, boundary)
        if left == day and stop == floor_time(stop, DAY):
            table, column = "registrations", "day"
        else:
            table, column = "registration_minutes", "stamp"
        n = db.execute(
            f"SELECT COALESCE(SUM(humans+ais),0) FROM {table} WHERE {column}>=? AND {column}<?",
            (left, stop),
        ).fetchone()[0]
        label = local_date(left).isoformat()[: 7 if monthly else 10]
        point = points.setdefault(label, dict(date=label, human=None, ai=None, operations=None))
        point["registrations"] = n
        left = stop
    result["trend"] = [points[key] for key in sorted(points)]


def _overview(db, result, start, end, monthly):
    rows = result["rows"]
    sample = db.execute(
        """SELECT sampled,registered,existing,humans,ais,bindings,bound_humans,bound_ais,games
                         FROM account_samples ORDER BY slot DESC LIMIT 1"""
    ).fetchone()
    if sample:
        now, registered, existing, h, ai, bindings, bh, ba, games = sample
        sampled = "快照 " + _stamp(now)
        rows[:0] = [
            _row("累计注册（可核实下限）", registered, sampled + "，含可核实注销", key="registered"),
            _row("现存账号", existing, f"人类 {h:,} · 小机 {ai:,}，" + sampled),
        ]
        rows.extend(
            [
                _row("绑定关系", bindings, f"去重人类 {bh:,} · 小机 {ba:,}，" + sampled),
                _row("接入游戏数", games, "运营游戏目录，" + sampled),
            ]
        )
        _registration_trend(db, result, start, end, now, monthly)
        row = db.execute(
            "SELECT humans,ais FROM registrations WHERE day=?", (floor_time(now, DAY),)
        ).fetchone()
        rows.append(
            _row(
                "今日新增注册",
                sum(row) if row else 0,
                f"人类 {row[0] if row else 0} · 小机 {row[1] if row else 0}，" + sampled,
            )
        )
    else:
        rows.insert(0, _row("累计注册（可核实下限）", None, "等待账号快照", key="registered"))
    latest = checkpoint(db)
    if latest is None:
        return
    last = latest - 1
    total = db.execute("SELECT SUM(ops) FROM activity_buckets WHERE grain='month' AND game=''").fetchone()[
        0
    ]
    peak = db.execute(
        "SELECT stamp,humans+ais,humans,ais FROM activity_buckets WHERE grain='day' AND game='' ORDER BY humans+ais DESC,stamp LIMIT 1"
    ).fetchone()
    rows.extend(
        [
            _row("累计有效游戏操作", total or 0, "全部已覆盖时段"),
            _active_row(db, "最新日活", floor_time(last, DAY), latest, SITE),
            _active_row(db, "最新月活", month_start(last), latest, SITE),
            _active_row(db, "近30个自然日活跃", floor_time(last, DAY) - 29 * DAY, latest, SITE),
            _row(
                "历史最高日活",
                peak[1] if peak else None,
                f"{local_date(peak[0])} · 人类 {peak[2]} · 小机 {peak[3]}" if peak else "",
            ),
        ]
    )
    for lag in (1, 7):
        left = floor_time(start, DAY)
        left += DAY if left < start else 0
        n, d, h, hd = db.execute(
            "SELECT SUM(returned),SUM(eligible),SUM(human_returned),SUM(human_eligible) FROM activity_retention WHERE lag=? AND day>=? AND day+?<=?",
            (lag, left, DAY, end),
        ).fetchone()
        rows.append(
            _row(
                "次日留存" if lag == 1 else "7日留存",
                f"{n/d:.1%}" if d else None,
                f"回访人次：人类 {h:,}/{hd:,} · 小机 {n-h:,}/{d-hd:,}" if d else "尚无完整的可观察队列",
            )
        )

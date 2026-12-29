"""Publish the early 2026 batch or settle a year after the trusted day buckets close."""
import argparse
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from functools import lru_cache
import hmac
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import time

from cedar_backend import annual, operations_statistics as stats, public_stats
from scripts import annual_records, annual_soup, annual_titles
from scripts.operations_statistics import DATA, ROOT, load_key

TESTS = annual_titles.CATALOGS[0]
TITLES = {
    "duel": "再来一局委员会主席", "turtle_soup": "汤底打捞员", "fishing": "河岸常驻代表",
    "burger": "双层芝士主理人", "eco": "一瓶宇宙的园丁", "ciyuwu": "词语饲养员",
    "ai_life": "平行人生体验官", "forest": "童话岔路勘探员", "bar": "深夜吧台留座人",
    "market": "菜篮里的大厨", "garden_cat": "猫爪认证园长", "camping_plaza": "篝火添柴员",
    "travel": "行李箱收藏家", "delve": "地下深度测量员", "jungle": "雨林求生队长",
    "workkk": "工位冒险家", "arcade": "街机厅包月选手", "leek": "逆风生长的韭菜",
    "nowhere": "门后世界漫游者", "autochess": "棋盘排兵师", "puzzle_box": "谜面拆封员",
    "memoria": "记忆车站值班员", "tarot": "星轨读牌人", "detroit": "分岔命运领航员",
    "candle": "烛光守夜人", "wake": "故事唤醒师", "white_room": "白房间寻路人",
    "crucible_echoes": "坩埚调音师", "imitator_td": "庭院布防专家", "moonlit": "月幕观测员",
    "kline_tea": "K线品茶师", "shared_craft": "手作间常客", "tests": "内心世界勘探员",
}


def _completed(src, start, end, owners=None):
    results = defaultdict(lambda: defaultdict(set))
    if src.execute("SELECT 1 FROM sqlite_master WHERE name='test_results'").fetchone():
        sql = "SELECT player_id,game,completed_at FROM test_results WHERE completed_at>=? AND completed_at<?"
        args = [start, end]
        if owners is not None:
            slots = [str(uid)+suffix for uid in owners for suffix in ("", ":2", ":3", ":4", ":5")]
            sql += " AND player_id IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(slots))
        for player, game, stamp in src.execute(sql, args):
            if game in TESTS and isinstance(player, str) and re.fullmatch(r"[1-9][0-9]*(?::[2-5])?", player):
                results[int(player.split(":")[0])][stamp].add(game)
    return results


def _profile(uid, ai, name, kind, icon, created, rank, group, until, completed, soup):
    joined = datetime.fromisoformat(created).date()
    frozen = {}
    daily = defaultdict(set)
    latest, stamps = {}, set()
    for stamp, tests in completed.get(uid, {}).items():
        for game in tests & annual_titles.CATALOGS[ai]:
            stamps.add(stamp)
            daily[stats.local_date(stamp)].add(game)
            latest[game] = max(stamp, latest.get(game, 0))
    if daily:
        # Freeze only IDs and dates. A later retest can replace a result before publication.
        frozen.update(timestamps=sorted(stamps), test_latest=latest,
                      completion_days=len(daily), peak=max(map(len, daily.values())))
    if (uid, ai) in soup:
        frozen["soup"] = soup[uid, ai]
    return dict(name=name, is_ai=bool(ai), joined=str(joined), rank=rank, category_rank=group,
                avatar=icon if kind == "emoji" and icon else ("🤖" if ai else "🙂"),
                days_here=(until-joined).days, tests=len(latest),
                **({"_frozen": frozen} if frozen else {}))


def _profiles(db, sessions, year, start, end, *, early=False):
    with closing(stats.read_only(sessions)) as src:
        completed = _completed(src, start, end)
    soup = annual_records.soup_snapshot(db, year, end)
    cutoff = datetime.fromtimestamp(end, stats.BJ).strftime("%Y-%m-%d %H:%M:%S")
    # Include the last observed day, even if only part of it was collected.
    until = stats.local_date(end-1) + timedelta(days=1)
    rows = db.execute("""SELECT id,is_ai,username,avatar_type,avatar_value,created_at,
        row_number() OVER (ORDER BY created_at,id),
        row_number() OVER (PARTITION BY is_ai ORDER BY created_at,id)
        FROM toy_users WHERE created_at<? AND (deleted_at IS NULL OR (? AND deleted_at>=?))
        AND is_ai IN (0,1)""", (cutoff, not early, cutoff))
    return {row[0]: _profile(*row, until, completed, soup) for row in rows}


def _state(db, year):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='annual_years'").fetchone():
        return None
    row = db.execute("SELECT published FROM annual_years WHERE year=?", (year,)).fetchone()
    if not row:
        return None
    if row[0]:
        return "archived"
    early = annual.early_batch(db, year)
    if not early:
        return "pending"
    return "frozen" if early.frozen else "early"


def _freeze(db, sessions, year, start, end, now):
    if now >= end + stats.DAY:
        raise ValueError("缺少年末在册快照，不能用当前账号补算历史顺序")
    # Pin latest-result metadata before it can be replaced. Prepare ranks and all
    # serialized rows outside the account write reservation.
    profiles = [(uid, year, int(p["is_ai"]), json.dumps(p, ensure_ascii=False))
                for uid, p in _profiles(db, sessions, year, start, end).items()]
    with db:
        db.execute("BEGIN IMMEDIATE")
        annual.install(db)
        state = _state(db, year)
        if state not in (None, "early"):
            return
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='account_deletion_jobs'").fetchone():
            if db.execute("""SELECT 1 FROM account_deletion_jobs WHERE status='complete'
                          AND completed_at_epoch>=? LIMIT 1""", (end,)).fetchone():
                raise ValueError("跨年后已有账号彻底注销，请使用零点一致性副本核验")
        if state == "early":
            # The live reports and exchanges remain intact throughout collector retries.
            db.executemany("INSERT INTO annual_final_profiles VALUES(?,?,?,?)", profiles)
            db.execute("UPDATE annual_early SET frozen=1 WHERE year=?", (year,))
        else:
            db.executemany("INSERT INTO annual_reports VALUES(?,?,?,?,NULL)", profiles)
            db.execute("INSERT INTO annual_years(year) VALUES(?)", (year,))


def _game_key(game, names):
    if game in TESTS or game == "tests":
        return "tests"
    if game == "soup":
        return "turtle_soup"
    if game in names and game not in ("attribute", "bdsmtest", "deeptalk") and not game.startswith("dt_"):
        return game


def _activity(src, key, roster, start, end, *, accounts, full_roster=False, include_tea=True):
    tag = hmac.digest(key, b"cedartoy:statistics:v1", "sha256").hex()
    if src.execute("SELECT version,key_tag FROM statistics_format").fetchall() != [(stats.VERSION, tag)]:
        raise ValueError("统计库版本或去重密钥不匹配")
    coverage = []
    for left, right in src.execute("""SELECT MAX(start,?),MIN(end,?) FROM activity_coverage
                                   WHERE start<? AND end>? ORDER BY start""", (start, end, end, start)):
        if coverage and left == coverage[-1][1]:
            coverage[-1][1] = right
        else:
            coverage.append([left, right])
    if not coverage or coverage[-1][1] < end:
        return None
    names = {g["game"]: g["name"] for g in public_stats._activity_catalog(
        index_path=ROOT / "index.html", ritual_display_name="星轨塔罗", identity_games=frozenset())}
    names["tests"] = "测试"
    if include_tea:
        names["kline_tea"] = "K线茶话会"  # The tea card is injected at runtime.
    else:
        names.pop("kline_tea", None)
    # The collector only merges events inside coverage, including partial first/last buckets.
    stops = [right for _, right in coverage]
    digest = stats.identity_digest(key)
    owners = ({}, {})
    for uid, ai in roster:
        owners[ai][digest("ai" if ai else "human", uid)] = uid

    bonds = annual_records.bindings(accounts, dict(roster), end)
    awards = annual_titles.Awards(start, end, coverage, _calendar(start), bonds, full_roster=full_roster)
    boundary_days = {day for _, day in awards.boundary}

    def buckets(grain):
        # Integer bucket boundaries are Beijing midnights/hours in UTC epoch seconds.
        # Also inspect the binding day. Only a bucket wholly after binding
        # proves a visit on a partial day, never an earlier action in that bucket.
        night = ""
        args = [grain, start, end]
        if grain == "hour":
            night = "AND ((stamp+28800)%86400<28800 OR (stamp-?)/86400 IN (SELECT value FROM json_each(?)))"
            args.extend((start, json.dumps(sorted(boundary_days))))
        for game, stamp, humans, machines in src.execute(f"""
                SELECT game,stamp,human_set,ai_set FROM activity_buckets
                WHERE grain=? AND stamp>=? AND stamp<? {night} ORDER BY stamp,game""", args):
            index = bisect_right(stops, stamp)
            if index == len(stops) or coverage[index][0] >= stamp + stats.STEPS[grain]:
                continue
            for role, (lookup, blob) in enumerate(zip(owners, (humans, machines))):
                if game in TESTS and game not in annual_titles.CATALOGS[role]:
                    continue
                if len(blob) % 32:
                    raise ValueError("统计桶格式错误")
                if lookup and blob:
                    yield game, stamp, lookup, blob, max(stamp, coverage[index][0])

    # One bit per Beijing day. Union aliases without retaining a set per game.
    days = defaultdict(lambda: defaultdict(int))
    for game, stamp, lookup, blob, lower in buckets("day"):
        offset = (stamp-start)//stats.DAY
        day = 1 << offset
        for member in stats.members(blob):
            uid = lookup.get(member)
            if uid is not None:
                days[uid][game] |= day
                if lower > stamp and offset in boundary_days:
                    awards.observe(uid, lower, offset, _game_key(game, names) or stats.SITE)

    # First qualifying Beijing hour, then source game ID. Keep just one sentence.
    moments = {}
    hours = defaultdict(lambda: [0, 0])
    for game, stamp, lookup, blob, lower in buckets("hour"):
        offset = (stamp-start)//stats.DAY
        day = 1 << offset
        local = datetime.fromtimestamp(stamp, stats.BJ)
        if offset in boundary_days:
            game_id = _game_key(game, names) or stats.SITE
            for member in stats.members(blob):
                uid = lookup.get(member)
                if (uid, offset) in awards.boundary and days.get(uid, {}).get(game, 0) & day:
                    awards.observe(uid, lower, offset, game_id)
        if local.hour >= 8:
            continue
        if game == stats.SITE:
            for member in stats.members(blob):
                uid = lookup.get(member)
                if uid is not None and days.get(uid, {}).get(stats.SITE, 0) & day:
                    hours[uid][int(local.hour >= 5)] |= day
            continue
        if local.hour > 5:
            continue
        game_id = _game_key(game, names)
        if not game_id:
            continue
        period = "清晨" if local.hour == 5 else "凌晨"
        action = "做测试" if game_id == "tests" else "玩"+names[game_id]
        line = f"{local.month} 月 {local.day} 日{period} {local.hour} 点多，你在{action}。"
        for member in stats.members(blob):
            uid = lookup.get(member)
            if uid is not None and uid not in moments and days.get(uid, {}).get(game, 0) & day:
                moments[uid] = line
    return coverage, days, names, moments, hours, awards


@lru_cache(maxsize=4)
def _calendar(start):
    # Shared by the whole roster. Month masks retain the same bit offsets as the year.
    months = {}
    left = start
    for month in range(stats.local_date(start).month, 13):
        right = stats.next_month(left)
        months[month] = ((1 << ((right-left)//stats.DAY))-1) << ((left-start)//stats.DAY)
        left = right
    return months


def _rhythm(active, masks, names, start):
    months, leaders = [], {}
    for month, window in _calendar(start).items():
        if not active & window:
            continue
        row = dict(month=month, active_days=(active & window).bit_count())
        months.append(row)
        candidates = ((key, mask & window) for key, mask in masks.items() if mask & window)
        best = min(candidates, key=annual_titles.game_rank, default=None)
        if best:
            game, played = best
            leaders[month] = game
            row.update(top=names[game], days=played.bit_count())
    info = {}
    if months:
        info["months"] = months
        info["peak_month"] = max(months, key=lambda row: row["active_days"])["month"]
    # Low bit first. Equal longest runs keep the earliest start.
    run = max(re.finditer("1+", bin(active)[2:][::-1]), key=lambda m: len(m[0]), default=None)
    if run and len(run[0]) >= 2:
        info.update(active_streak=len(run[0]), streak_from=str(stats.local_date(start+run.start()*stats.DAY)),
                    streak_to=str(stats.local_date(start+(run.end()-1)*stats.DAY)))
    return info, leaders


def _play_record(game, mask, leaders, start):
    # A champion's exact monthly count already appears in the chart.
    best = consecutive = last = played = 0
    counts = []
    for month, window in _calendar(start).items():
        champion = leaders.get(month) == game
        consecutive = consecutive+1 if champion else 0
        if consecutive > best:
            best, last = consecutive, month
        if mask & window:
            played += 1
            if not champion:
                counts.append(((mask & window).bit_count(), month))
    if best >= 3:
        return f"{last-best+1} 至 {last} 月，连续 {best} 个月最常玩"
    if counts:
        n, month = max(counts)
        if n >= 2:
            return f"{month} 月玩了 {n} 天"
    if played > 1:
        return f"{played} 个月都有足迹"
    recent = stats.local_date(start+(mask.bit_length()-1)*stats.DAY)
    return f"{recent.month} 月 {recent.day} 日打卡"


def _record_limit(is_ai):
    return annual.MCP_TOP if is_ai else 3


def _report(activity, spans, names, start, facts=None, *, record_limit=3, awards=None,
            uid=None, profile=None, hours=(0, 0)):
    facts = facts or {}
    masks = defaultdict(int)
    talks = 0
    for game, mask in activity.items():
        if not mask:
            continue
        if game == "deeptalk" or game.startswith("dt_"):
            talks |= mask
        elif game in TESTS and profile and game not in annual_titles.CATALOGS[int(profile["is_ai"])]:
            continue
        elif key := _game_key(game, names):
            masks[key] |= mask
    active = activity.get(stats.SITE, 0)
    rhythm, leaders = _rhythm(active, masks, names, start)
    games = []
    for key, mask in sorted(masks.items(), key=annual_titles.game_rank):
        last = stats.local_date(start+(mask.bit_length()-1)*stats.DAY)
        row = dict(id=key, name=names[key], days=mask.bit_count(), last=str(last))
        if len(games) < record_limit:
            if key == "puzzle_box" and facts.get("solved"):
                row["record"] = f"年内解开 {facts['solved']} 道谜题"
            else:
                row["record"] = _play_record(key, mask, leaders, start)
        games.append(row)
    title = TITLES.get(games[0]["id"], "游戏探路人") if games else None
    highlights = {}
    mind = {key: facts[key] for key in ("completed", "completion_days", "peak", "submissions") if facts.get(key)}
    if talks:
        mind["talk_days"] = talks.bit_count()
    if masks.get("tests") and not mind.get("completed"):
        mind["test_days"] = masks["tests"].bit_count()
    if mind:
        highlights["mind"] = mind
    extra = []
    for game, key in (("duel", "duel"), ("turtle_soup", "soup"), ("tests", "completed")):
        if facts.get(key):
            if game != "tests":
                highlights[key] = facts[key]
            if not masks.get(game):
                extra.append(dict(id=game, name=names[game]))
    report = dict(coverage=spans, active_days=active.bit_count(), game_count=len(games)+len(extra),
                  games=games, unranked=extra, talk_days=talks.bit_count(), title=title,
                  highlights=highlights, **rhythm)
    if awards is not None:
        awards.personal(uid, profile, report, active, masks, leaders, [mask.bit_count() for mask in hours])
    return report


def build_reports(result, roster, start, end, accounts, sessions, duel, tarot, profiles, *,
                  soup_days=None, key=None, kline_runtime=None, kline_review=False):
    coverage, days, names, moments, hours, awards = result
    owners = dict(roster)
    if start == annual_soup.START:
        if soup_days is None and annual_soup.DEFAULT.exists():
            soup_days = annual_soup.DEFAULT
        if soup_days is not None:
            annual_soup.merge(soup_days, key, accounts, roster, end, days)

    def mark(uid, game, stamp):
        # Coverage describes the collector only. Independent, attributable events
        # fill individual Beijing days without extending the collector's spans.
        if start <= stamp < end:
            day = (int(stamp)-start)//stats.DAY
            awards.observe(uid, stamp, day, game)
            bit = 1 << day
            days[uid][game] |= bit
            days[uid][stats.SITE] |= bit

    if kline_runtime is not None or (kline_review and not awards.full):
        annual_records.tea_days(accounts, owners, start, end, mark, runtime=kline_runtime,
                                review=kline_review and not awards.full)
    facts = annual_records.highlights(owners, start, end, mark, accounts=accounts,
                                      sessions=sessions, duel=duel, awards=awards)
    spans = [[datetime.fromtimestamp(t, stats.BJ).strftime("%Y-%m-%d %H:%M:%S") for t in span] for span in coverage]
    targets, reports = defaultdict(dict), {}
    for uid, ai in roster:
        profile = profiles[uid]
        evidence = facts.get(uid, {})
        if profile.get("tests"):
            evidence["completed"] = profile["tests"]
        frozen = profile.pop("_frozen", {})
        if latest := frozen.pop("test_latest", None):
            awards.tests[uid] = latest
        for stamp in frozen.pop("timestamps", []):
            mark(uid, "tests", stamp)
        # Frozen cumulative counts replace retained log counts, never add to them.
        evidence.update(frozen)
        limit = _record_limit(ai)
        report = reports[uid] = _report(days.get(uid, {}), spans, names, start, evidence,
                                        record_limit=limit, awards=awards, uid=uid, profile=profile,
                                        hours=hours.get(uid, (0, 0)))
        if uid in moments:
            report["moment"] = moments[uid]
        for game in report["games"][:limit]:
            if game["id"] not in ("duel", "turtle_soup", "tests", "puzzle_box"):
                targets[game["id"]][uid] = ai
    awards.finish(reports, profiles, days)
    details = annual_records.collect(targets, start, end, sessions=sessions, tarot=tarot)
    for uid, ai in roster:
        for game in reports[uid]["games"][:_record_limit(ai)]:
            key = game["id"]
            if record := details.get(key, {}).get(uid):
                game["record"] = record
    return reports


def generate(accounts, sessions, statistics, key_file, year, *, now=None, duel=None, tarot=None,
             soup_days=None, kline_runtime=None, early_2026=False):
    now = time.time() if now is None else now
    start, end = (stats.midnight(date(y, 1, 1)) for y in (year, year+1))
    if early_2026:
        if year != 2026 or not end-2*stats.DAY <= now < end:
            raise ValueError("提前正式发布仅限北京时间 2026 年 12 月 30–31 日")
    elif year < annual.FIRST_YEAR or now < end:
        raise ValueError("年度尚未结束或不在支持范围")
    with closing(sqlite3.connect(Path(accounts).resolve().as_uri()+"?mode=rw", uri=True, timeout=10)) as db:
        state = _state(db, year)
        if state == "archived":
            return "已归档"
        if early_2026 and state is not None:
            if state == "early":
                return "已提前发布"
            raise ValueError("年末名单已冻结，不能提前发布")
        if not early_2026 and state in (None, "early"):
            _freeze(db, sessions, year, start, end, now)
            state = _state(db, year)
            if state == "archived":
                return "已归档"
        with closing(stats.read_only(statistics)) as src:
            src.execute("BEGIN")
            if early_2026:
                # Read the checkpoint and partial day buckets in the same snapshot.
                end = stats.checkpoint(src)
                if type(end) is not int or not start < end <= now:
                    raise ValueError("统计采集时间无效")
                as_of = datetime.fromtimestamp(end, stats.BJ).strftime("%Y-%m-%d %H:%M:%S")
                profiles = _profiles(db, sessions, year, start, end, early=True)
                if not profiles:
                    raise ValueError("提前发布名单为空")
            else:
                table = "annual_final_profiles" if state == "frozen" else "annual_reports"
                profiles = {uid: json.loads(profile) for uid, profile in db.execute(
                    f"SELECT user_id,profile FROM {table} WHERE year=?", (year,))}
            roster = [(uid, int(p["is_ai"])) for uid, p in profiles.items()]
            key = load_key(key_file)
            # No review actors or private game labels in the public 2026 batch.
            include_tea = year != 2026 or (kline_runtime is not None and
                                           os.getenv("KLINE_TEA_MODE") not in ("preview", "review"))
            result = _activity(src, key, roster, start, end, accounts=accounts, full_roster=True,
                               include_tea=include_tea)
        if result is None:
            if early_2026:
                raise ValueError("暂无可用统计覆盖")
            return "等待统计覆盖至年末"
        reports = build_reports(result, roster, start, end, accounts, sessions, duel, tarot, profiles,
                                soup_days=soup_days, key=key, kline_runtime=kline_runtime)
        del result
        if reports.keys() != profiles.keys():
            raise ValueError("年报名单不完整")
        rows = [(uid, year, ai, json.dumps(profiles[uid], ensure_ascii=False),
                 json.dumps(reports[uid], ensure_ascii=False, separators=(",", ":"))) for uid, ai in roster]
        return _publish(db, year, state, roster, rows, as_of if early_2026 else None)


def _publish(db, year, state, roster, rows, as_of):
    """Recheck the state under the writer lock. Never replace pairs or entries."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = _state(db, year)
        if current == "archived":
            return "已归档"
        if current != state:
            if as_of and current == "early":
                return "已提前发布"
            raise ValueError("生成期间归档状态已变化，请重试")
        if as_of:
            annual.install(db)
            live = dict(db.execute("""SELECT id,is_ai FROM toy_users WHERE created_at<?
                                     AND deleted_at IS NULL AND is_ai IN (0,1)""", (as_of,)))
            if live != dict(roster):
                raise ValueError("生成期间在册账号已变化，请重试")
            db.execute("INSERT INTO annual_years(year) VALUES(?)", (year,))
            if db.executemany("INSERT INTO annual_reports VALUES(?,?,?,?,?)", rows).rowcount != len(rows):
                raise ValueError("年报写入不完整")
            db.execute("INSERT INTO annual_early(year,as_of) VALUES(?,?)", (year, as_of))
            return "已提前发布 %d 份，足迹截至北京时间 %s" % (len(rows), as_of)
        if state == "frozen":
            # Do not reinsert anyone purged while reports were being assembled.
            if dict(db.execute("SELECT user_id,is_ai FROM annual_final_profiles WHERE year=?",
                               (year,))) != dict(roster):
                raise ValueError("生成期间冻结名单已变化，请重试")
            db.execute("DELETE FROM annual_reports WHERE year=?", (year,))
            if db.executemany("INSERT INTO annual_reports VALUES(?,?,?,?,?)", rows).rowcount != len(rows):
                raise ValueError("年报写入不完整")
            db.execute("DELETE FROM annual_final_profiles WHERE year=?", (year,))
            db.execute("DELETE FROM annual_early WHERE year=?", (year,))
        else:
            db.executemany("""UPDATE annual_reports SET profile=?,report=? WHERE user_id=? AND year=?
                              AND report IS NULL""", ((p, r, uid, y) for uid, y, _, p, r in rows))
        db.execute("UPDATE annual_years SET published=1 WHERE year=?", (year,))
    return "归档完成"


def add_sources(parser):
    parser.add_argument("--kline-runtime", type=Path, help="正式茶话会运行根，只读 production/analytics.sqlite")
    parser.add_argument("--soup-days", type=Path,
                        help="2026 私有海龟汤日期集合")
    parser.add_argument("--accounts", type=Path, default=os.getenv("TURTLE_SOUP_DB", ROOT/"turtle-soup/backend/turtle_soup.db"))
    parser.add_argument("--sessions", type=Path, default=os.getenv("SESSIONS_DB", DATA/"sessions.db"))
    parser.add_argument("--statistics", type=Path, default=os.getenv("STATISTICS_DB", DATA/"statistics.db"))
    parser.add_argument("--duel", type=Path, default=os.getenv("DUEL_DB_PATH", ROOT/"vendor/duel/data/duel.db"))
    parser.add_argument("--tarot", type=Path, default=os.getenv("TAROT_DB_PATH", DATA/"tarot_sessions.db"))
    parser.add_argument("--key-file", type=Path, default=DATA/".statistics-key")


def announce_2026(accounts, sessions):
    """Cron only, after the independent archive transaction has committed."""
    now = datetime.now(stats.BJ)
    if now.year != 2027 or not annual.promotion_open(now):
        return "不在公告发布期"
    with closing(stats.read_only(accounts)) as db:
        row = db.execute("""SELECT r.report FROM annual_reports r
                            JOIN annual_years y ON y.year=r.year
                            WHERE r.year=2026 AND y.published=1 AND r.is_ai=0
                              AND r.report IS NOT NULL LIMIT 1""").fetchone()
    if not row or "games" not in json.loads(row[0]):
        return "等待正式归档"
    import announcements
    created = announcements.create_announcement(
        ann_id="annual_2026_20270101", ann_type="notice", title="2026 年度报告",
        content="从「我的」打开年度报告，回顾这一年的足迹。和搭档互选最爱、互寄新年寄语，双方提交后分别揭晓。1 月 16 日起可在「历史 → 我」底部回看。",
        target_game="all", pinned_until="2027-01-16 00:00:00", force_mcp_push=False,
        if_absent=True, db_path=sessions)
    return "已发布年报公告" if created else "同 ID 或同标题公告已存在，跳过"


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    add_sources(parser)
    parser.add_argument("--year", type=int)
    parser.add_argument("--early-2026", action="store_true", help="仅 12 月 30–31 日提前正式发布全量年报，不发公告")
    parser.add_argument("--announce-2026", action="store_true", help="2026 正式归档后发布一次年报公告")
    args = parser.parse_args()
    if args.early_2026 and (args.announce_2026 or args.year not in (None, 2026)):
        parser.error("--early-2026 仅限 2026，不能同时发公告")
    if args.year is None:
        args.year = 2026 if args.early_2026 else datetime.now(stats.BJ).year-1
    announce = args.announce_2026
    del args.announce_2026
    print(generate(**vars(args)))
    if announce and args.year == 2026:
        try:
            print(announce_2026(args.accounts, args.sessions))
        except Exception:
            logging.exception("年报公告发布失败，归档不受影响，可重试")


if __name__ == "__main__":
    main()

"""Freeze the roster at New Year, publish once the trusted day buckets close."""
import argparse
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime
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
from cedar_backend.human_tests import HUMAN_TEST_GAMES
from scripts import annual_records, annual_soup
from scripts.operations_statistics import DATA, ROOT, load_key

TESTS = set(HUMAN_TEST_GAMES) | set(public_stats.PERSONALITY_TITLES) | set(public_stats.SCALES) | {"bdsmtest"}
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
    "shared_craft": "手作间常客", "tests": "内心世界勘探员",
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
    for stamp, tests in completed.get(uid, {}).items():
        daily[stats.local_date(stamp)].update(tests)
    if daily:
        frozen.update(timestamps=list(completed[uid]), completion_days=len(daily), peak=max(map(len, daily.values())))
    if (uid, ai) in soup:
        frozen["soup"] = soup[uid, ai]
    return dict(name=name, is_ai=bool(ai), joined=str(joined), rank=rank, category_rank=group,
                avatar=icon if kind == "emoji" and icon else ("🤖" if ai else "🙂"),
                days_here=(until-joined).days, tests=len(set().union(*daily.values())),
                **({"_frozen": frozen} if frozen else {}))


def _freeze(db, sessions, year, start, end, now):
    if now >= end + stats.DAY:
        raise ValueError("缺少年末在册快照，不能用当前账号补算历史顺序")
    # Pin latest-result metadata before it can be replaced. Prepare ranks and all
    # serialized rows outside the account write reservation.
    with closing(stats.read_only(sessions)) as src:
        completed = _completed(src, start, end)
    soup = annual_records.soup_snapshot(db, year, end)
    cutoff = f"{year+1}-01-01 00:00:00"
    rows = db.execute("""SELECT id,is_ai,username,avatar_type,avatar_value,created_at,
        row_number() OVER (ORDER BY created_at,id),
        row_number() OVER (PARTITION BY is_ai ORDER BY created_at,id)
        FROM toy_users WHERE created_at<? AND (deleted_at IS NULL OR deleted_at>=?)
        AND is_ai IN (0,1)""", (cutoff, cutoff))
    profiles = []
    for uid, ai, name, kind, icon, created, rank, group in rows:
        profile = _profile(uid, ai, name, kind, icon, created, rank, group, date(year+1, 1, 1), completed, soup)
        profiles.append((uid, year, ai, json.dumps(profile, ensure_ascii=False)))
    with db:
        db.execute("BEGIN IMMEDIATE")
        annual.install(db)
        if db.execute("SELECT 1 FROM annual_years WHERE year=?", (year,)).fetchone():
            return
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='account_deletion_jobs'").fetchone():
            if db.execute("""SELECT 1 FROM account_deletion_jobs WHERE status='complete'
                          AND completed_at_epoch>=? LIMIT 1""", (end,)).fetchone():
                raise ValueError("跨年后已有账号彻底注销，请使用零点一致性副本核验")
        db.executemany("INSERT INTO annual_reports VALUES(?,?,?,?,NULL)", profiles)
        db.execute("INSERT INTO annual_years(year) VALUES(?)", (year,))


def _game_key(game, names):
    if game in TESTS or game == "tests":
        return "tests"
    if game == "soup":
        return "turtle_soup"
    if game in names and game not in ("attribute", "deeptalk") and not game.startswith("dt_"):
        return game


def _activity(src, key, roster, start, end):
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
    # The collector only merges events inside coverage, including partial first/last buckets.
    stops = [right for _, right in coverage]
    digest = stats.identity_digest(key)
    owners = ({}, {})
    for uid, ai in roster:
        owners[ai][digest("ai" if ai else "human", uid)] = uid

    def buckets(grain):
        # Integer bucket boundaries are Beijing midnights/hours in UTC epoch seconds.
        night = "AND game<>'' AND (stamp+28800)%86400<21600" if grain == "hour" else ""
        for game, stamp, humans, machines in src.execute(f"""
                SELECT game,stamp,human_set,ai_set FROM activity_buckets
                WHERE grain=? AND stamp>=? AND stamp<? {night} ORDER BY stamp,game""", (grain, start, end)):
            index = bisect_right(stops, stamp)
            if index == len(stops) or coverage[index][0] >= stamp + stats.STEPS[grain]:
                continue
            for lookup, blob in zip(owners, (humans, machines)):
                if len(blob) % 32:
                    raise ValueError("统计桶格式错误")
                if lookup and blob:
                    yield game, stamp, lookup, blob

    # One bit per Beijing day. Union aliases without retaining a set per game.
    days = defaultdict(lambda: defaultdict(int))
    for game, stamp, lookup, blob in buckets("day"):
        day = 1 << ((stamp-start)//stats.DAY)
        for member in stats.members(blob):
            uid = lookup.get(member)
            if uid is not None:
                days[uid][game] |= day

    # First qualifying Beijing hour, then source game ID. Keep just one sentence.
    moments = {}
    for game, stamp, lookup, blob in buckets("hour"):
        game_id = _game_key(game, names)
        if not game_id:
            continue
        local = datetime.fromtimestamp(stamp, stats.BJ)
        day = 1 << ((stamp-start)//stats.DAY)
        period = "清晨" if local.hour == 5 else "凌晨"
        action = "做测试" if game_id == "tests" else "玩"+names[game_id]
        line = f"{local.month} 月 {local.day} 日{period} {local.hour} 点多，你在{action}。"
        for member in stats.members(blob):
            uid = lookup.get(member)
            if uid is not None and days.get(uid, {}).get(game, 0) & day:
                moments[uid] = line
                del lookup[member]
        if not any(owners):
            break
    return coverage, days, names, moments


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


def _rank(item):
    game, mask = item
    return -mask.bit_count(), -mask.bit_length(), game


def _rhythm(active, masks, names, start):
    months, leaders = [], {}
    for month, window in _calendar(start).items():
        if not active & window:
            continue
        row = dict(month=month, active_days=(active & window).bit_count())
        months.append(row)
        candidates = ((key, mask & window) for key, mask in masks.items() if mask & window)
        best = min(candidates, key=_rank, default=None)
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


def _report(activity, spans, names, start, facts=None, *, record_limit=3):
    facts = facts or {}
    masks = defaultdict(int)
    talks = 0
    for game, mask in activity.items():
        if not mask:
            continue
        if game == "deeptalk" or game.startswith("dt_"):
            talks |= mask
        elif key := _game_key(game, names):
            masks[key] |= mask
    active = activity.get(stats.SITE, 0)
    rhythm, leaders = _rhythm(active, masks, names, start)
    games = []
    for key, mask in sorted(masks.items(), key=_rank):
        last = stats.local_date(start+(mask.bit_length()-1)*stats.DAY)
        row = dict(id=key, name=names[key], days=mask.bit_count(), last=str(last))
        if len(games) < record_limit:
            if key == "puzzle_box" and facts.get("solved"):
                row["record"] = f"年内解开 {facts['solved']} 道谜题"
            else:
                row["record"] = _play_record(key, mask, leaders, start)
        games.append(row)
    title = TITLES.get(games[0]["id"], "游戏探路人") if games else None
    if len(games) >= 12 and games[0]["days"] == games[2]["days"]:
        title = "不偏科的游戏收藏家"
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
    return dict(coverage=spans, active_days=active.bit_count(), game_count=len(games)+len(extra),
                games=games, unranked=extra, talk_days=talks.bit_count(), title=title,
                highlights=highlights, **rhythm)


def build_reports(result, roster, start, end, accounts, sessions, duel, tarot, profiles, *,
                  soup_days=None, key=None):
    coverage, days, names, moments = result
    if start == annual_soup.START:
        if soup_days is None and annual_soup.DEFAULT.exists():
            soup_days = annual_soup.DEFAULT
        if soup_days is not None:
            annual_soup.merge(soup_days, key, accounts, roster, end, days)

    def mark(uid, game, stamp):
        # Coverage describes the collector only. Independent, attributable events
        # fill individual Beijing days without extending the collector's spans.
        if start <= stamp < end:
            bit = 1 << ((int(stamp)-start)//stats.DAY)
            days[uid][game] |= bit
            days[uid][stats.SITE] |= bit

    facts = annual_records.highlights(dict(roster), start, end, mark, accounts=accounts,
                                      sessions=sessions, duel=duel)
    spans = [[datetime.fromtimestamp(t, stats.BJ).strftime("%Y-%m-%d %H:%M:%S") for t in span] for span in coverage]
    targets, reports = defaultdict(dict), {}
    for uid, ai in roster:
        profile = profiles[uid]
        evidence = facts.get(uid, {})
        if profile.get("tests"):
            evidence["completed"] = profile["tests"]
        frozen = profile.pop("_frozen", {})
        for stamp in frozen.pop("timestamps", []):
            mark(uid, "tests", stamp)
        # Frozen cumulative counts replace retained log counts, never add to them.
        evidence.update(frozen)
        limit = _record_limit(ai)
        report = reports[uid] = _report(days.get(uid, {}), spans, names, start, evidence, record_limit=limit)
        if uid in moments:
            report["moment"] = moments[uid]
        for game in report["games"][:limit]:
            if game["id"] not in ("duel", "turtle_soup", "tests", "puzzle_box"):
                targets[game["id"]][uid] = ai
    details = annual_records.collect(targets, start, end, sessions=sessions, tarot=tarot)
    for uid, ai in roster:
        for game in reports[uid]["games"][:_record_limit(ai)]:
            key = game["id"]
            if record := details.get(key, {}).get(uid):
                game["record"] = record
    return reports


def generate(accounts, sessions, statistics, key_file, year, *, now=None, duel=None, tarot=None, soup_days=None):
    now = time.time() if now is None else now
    start, end = (stats.midnight(date(y, 1, 1)) for y in (year, year+1))
    if year < annual.FIRST_YEAR or now < end:
        raise ValueError("年度尚未结束或不在支持范围")
    with closing(sqlite3.connect(Path(accounts).resolve().as_uri()+"?mode=rw", uri=True, timeout=10)) as db:
        installed = db.execute("SELECT 1 FROM sqlite_master WHERE name='annual_years'").fetchone()
        if not installed or not db.execute("SELECT 1 FROM annual_years WHERE year=?", (year,)).fetchone():
            _freeze(db, sessions, year, start, end, now)
        if db.execute("SELECT published FROM annual_years WHERE year=?", (year,)).fetchone()[0]:
            return "已归档"
        rows = db.execute("SELECT user_id,is_ai,profile FROM annual_reports WHERE year=?", (year,)).fetchall()
        roster = [(uid, ai) for uid, ai, _ in rows]
        with closing(stats.read_only(statistics)) as src:
            src.execute("BEGIN")
            key = load_key(key_file)
            result = _activity(src, key, roster, start, end)
        if result is None:
            return "等待统计覆盖至年末"
        profiles = {uid: json.loads(profile) for uid, _, profile in rows}
        del rows
        reports = build_reports(result, roster, start, end, accounts, sessions, duel, tarot, profiles,
                                soup_days=soup_days, key=key)
        del result  # Release the per-owner day masks before serializing the archive.
        updates = [(json.dumps(report, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(profiles[uid], ensure_ascii=False), uid, year)
                   for uid, report in reports.items()]
        # Publish atomically. A concurrent deletion cannot resurrect any account.
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.executemany("""UPDATE annual_reports SET report=?,profile=? WHERE user_id=? AND year=?
                              AND report IS NULL""", updates)
            db.execute("UPDATE annual_years SET published=1 WHERE year=?", (year,))
        return "归档完成"


def add_sources(parser):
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
    parser.add_argument("--year", type=int, default=datetime.now(stats.BJ).year-1)
    parser.add_argument("--announce-2026", action="store_true", help="2026 正式归档后发布一次年报公告")
    args = parser.parse_args()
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

"""Freeze the roster at New Year, publish once the trusted day buckets close."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from cedar_backend import annual, operations_statistics as stats, public_stats
from cedar_backend.human_tests import HUMAN_TEST_GAMES
from scripts import annual_records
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
    "shared_craft": "手作间常客",
}


def _completed(src, start, end, owners=None):
    results = defaultdict(set)
    if src.execute("SELECT 1 FROM sqlite_master WHERE name='test_results'").fetchone():
        sql = "SELECT player_id,game FROM test_results WHERE completed_at>=? AND completed_at<?"
        args = [start, end]
        if owners is not None:
            slots = [str(uid)+suffix for uid in owners for suffix in ("", ":2", ":3", ":4", ":5")]
            sql += " AND player_id IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(slots))
        for player, game in src.execute(sql, args):
            if game in TESTS and isinstance(player, str) and re.fullmatch(r"[1-9][0-9]*(?::[2-5])?", player):
                results[int(player.split(":")[0])].add(game)
    return results


def _profile(uid, ai, name, kind, icon, created, rank, group, until, completed):
    joined = datetime.fromisoformat(created).date()
    return dict(name=name, is_ai=bool(ai), joined=str(joined), rank=rank, category_rank=group,
                avatar=icon if kind == "emoji" and icon else ("🤖" if ai else "🙂"),
                days_here=(until-joined).days, tests=len(completed.get(uid, ())))


def _freeze(db, sessions, year, start, end, now):
    if now >= end + stats.DAY:
        raise ValueError("缺少年末在册快照，不能用当前账号补算历史顺序")
    # Pin latest-result metadata before it can be replaced. Prepare ranks and all
    # serialized rows outside the account write reservation.
    with closing(stats.read_only(sessions)) as src:
        completed = _completed(src, start, end)
    cutoff = f"{year+1}-01-01 00:00:00"
    rows = db.execute("""SELECT id,is_ai,username,avatar_type,avatar_value,created_at,
        row_number() OVER (ORDER BY created_at,id),
        row_number() OVER (PARTITION BY is_ai ORDER BY created_at,id)
        FROM toy_users WHERE created_at<? AND (deleted_at IS NULL OR deleted_at>=?)
        AND is_ai IN (0,1)""", (cutoff, cutoff))
    profiles = []
    for uid, ai, name, kind, icon, created, rank, group in rows:
        profile = _profile(uid, ai, name, kind, icon, created, rank, group, date(year+1, 1, 1), completed)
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
    # Keep this inverse lookup in process memory only. Never expose it to the Web service.
    digest = stats.identity_digest(key)
    owners = {digest("ai" if ai else "human", uid): uid for uid, ai in roster}
    # One bit per Beijing day. Union aliases without retaining a set per game.
    days = defaultdict(lambda: defaultdict(int))
    for game, stamp, human_set, ai_set in src.execute("""
            SELECT game,stamp,human_set,ai_set FROM activity_buckets
            WHERE grain='day' AND stamp>=? AND stamp<? ORDER BY stamp,game""", (start, end)):
        day = 1 << ((stamp-start)//stats.DAY)
        if game == "soup":
            game = "turtle_soup"
        for blob in (human_set, ai_set):
            if len(blob) % 32:
                raise ValueError("日桶格式错误")
            for member in stats.members(blob):
                uid = owners.get(member)
                if uid is not None:
                    days[uid][game] |= day
    return coverage, days


def _report(activity, spans, names, start):
    games, talks = [], 0
    for game, mask in activity.items():
        if game == "deeptalk" or game.startswith("dt_"):
            talks |= mask
        elif game in names and game not in TESTS and game != "attribute":
            stamp = start + (mask.bit_length()-1)*stats.DAY
            games.append(dict(id=game, name=names[game], days=mask.bit_count(), last=stamp))
    games.sort(key=lambda g: (-g["days"], -g["last"], g["id"]))
    for game in games:
        game["last"] = str(stats.local_date(game["last"]))
    title = TITLES.get(games[0]["id"], "游戏探路人") if games else None
    if len(games) >= 12 and games[0]["days"] == games[2]["days"]:
        title = "不偏科的游戏收藏家"
    return dict(coverage=spans, active_days=activity.get(stats.SITE, 0).bit_count(), game_count=len(games),
                games=games, talk_days=talks.bit_count(), title=title)


def _streak(game, mask):
    # Web actions on a bound save belong to the actor. The save's progress does not.
    visits = {"garden_cat": "来花园", "eco": "到访池塘", "forest": "走进森林",
              "workkk": "来打工", "detroit": "探索底特律", "camping_plaza": "来露营",
              "nowhere": "漫游乌有乡"}
    if game in visits:
        longest = max(map(len, bin(mask)[2:].split("0")))
        if longest >= 2:
            return f"最长连续 {longest} 天{visits[game]}"


def build_reports(result, roster, start, end, accounts, sessions, duel, tarot):
    coverage, days = result
    names = {g["game"]: g["name"] for g in public_stats._activity_catalog(
        index_path=ROOT / "index.html", ritual_display_name="星轨塔罗", identity_games=frozenset())}
    spans = [[datetime.fromtimestamp(t, stats.BJ).strftime("%Y-%m-%d %H:%M:%S") for t in span] for span in coverage]
    targets, reports = defaultdict(dict), {}
    for uid, ai in roster:
        report = reports[uid] = _report(days.get(uid, {}), spans, names, start)
        for game in report["games"][:3]:
            targets[game["id"]][uid] = ai
    details = annual_records.collect(targets, start, end, accounts=accounts, sessions=sessions,
                                     duel=duel, tarot=tarot)
    for uid, report in reports.items():
        for game in report["games"][:3]:
            key = game["id"]
            record = details[key].get(uid) or _streak(key, days[uid][key])
            if record:
                game["record"] = record
    return reports


def generate(accounts, sessions, statistics, key_file, year, *, now=None, duel=None, tarot=None):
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
        roster = db.execute("SELECT user_id,is_ai FROM annual_reports WHERE year=?", (year,)).fetchall()
        with closing(stats.read_only(statistics)) as src:
            src.execute("BEGIN")
            result = _activity(src, load_key(key_file), roster, start, end)
        if result is None:
            return "等待统计覆盖至年末"
        reports = build_reports(result, roster, start, end, accounts, sessions, duel, tarot)
        updates = [(json.dumps(report, ensure_ascii=False, separators=(",", ":")), uid, year)
                   for uid, report in reports.items()]
        # Publish atomically. A concurrent deletion cannot resurrect any account.
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.executemany("""UPDATE annual_reports SET report=? WHERE user_id=? AND year=?
                              AND report IS NULL""", updates)
            db.execute("UPDATE annual_years SET published=1 WHERE year=?", (year,))
        return "归档完成"


def add_sources(parser):
    parser.add_argument("--accounts", type=Path, default=os.getenv("TURTLE_SOUP_DB", ROOT/"turtle-soup/backend/turtle_soup.db"))
    parser.add_argument("--sessions", type=Path, default=os.getenv("SESSIONS_DB", DATA/"sessions.db"))
    parser.add_argument("--statistics", type=Path, default=os.getenv("STATISTICS_DB", DATA/"statistics.db"))
    parser.add_argument("--duel", type=Path, default=os.getenv("DUEL_DB_PATH", ROOT/"vendor/duel/data/duel.db"))
    parser.add_argument("--tarot", type=Path, default=os.getenv("TAROT_DB_PATH", DATA/"tarot_sessions.db"))
    parser.add_argument("--key-file", type=Path, default=DATA/".statistics-key")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    add_sources(parser)
    parser.add_argument("--year", type=int, default=datetime.now(stats.BJ).year-1)
    print(generate(**vars(parser.parse_args())))


if __name__ == "__main__":
    main()

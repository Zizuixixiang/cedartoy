"""Offline annual awards. Masks are Beijing days, low bit first. Never serialize evidence."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
import re

from cedar_backend.operations_statistics import DAY, local_date
from cedar_backend.human_tests import HUMAN_TEST_GAMES
from cedar_backend.personality_tests import TITLES as PERSONALITY_TESTS
from deeptalk.catalog import TOPICS
from research_scales import SCALES, MCP_GAMES

# The seven legacy tests and the personality collection are playable on both sides.
# The external attribute link is outside both catalogs.
BASE = frozenset(HUMAN_TEST_GAMES) | PERSONALITY_TESTS.keys()
CATALOGS = (BASE | SCALES.keys(), BASE | MCP_GAMES)
PERSONALITY = {"mbti", "enneagram"} | PERSONALITY_TESTS.keys()

# Thresholds are inclusive. Site records replace the tier in the same series.
SERIES = (
    ("把这里当家了", "活跃 {} 天", ((10, "常来坐坐"), (30, "熟门熟路"), (60, "这里有我的固定座位"))),
    ("全场我都熟", "玩过 {} 款", ((3, "先玩三样"), (5, "什么都想试试"), (10, "游戏图鉴收藏家"), (20, "游戏厅巡游家"))),
    ("打卡比上班还准时", "连续活跃 {} 天", ((7, "一周无休"), (14, "风雨无阻"), (30, "全勤候选人"))),
    ("你居然还记得我", "相隔 {} 个完整空白日又来了", ((14, "久别重逢"), (30, "失踪人口回归"), (60, "闭关结束"))),
)
TEST_TIERS = ((3, "初识自己"), (10, "自我研究员"), (20, "内心宇宙观测员"))
PERSONAL = SERIES + (
    ("测试狂魔", "单日完成 {} 种不同测试", ((5, "再测最后一个"),)),
    ("自我探索永无止境", "有 {} 天参与测试", ()),
    ("年度话痨", "全年提交 {} 轮深聊", ()),
    ("灵魂访谈家", "有 {} 天提交深聊答卷", ()),
    ("这局我能打到明年", "双弈从建房到结算跨了 {} 个自然日，非净时长", ()),
)
PAIRED = (
    ("年度最忙搭档", "有 {} 天双方都活跃", ((7, "老地方见"), (30, "天天见面不嫌多"))),
    ("如胶似漆", "连续 {} 天双方都活跃", ((7, "形影不离"),)),
    ("相爱相杀", "双弈直接交手 {} 局", ()),
    ("灵魂搭档", "双方同轮提交深聊共 {} 轮", ((5, "交换日记"),)),
    ("另一个我", "双方都完成了 {} 种相同测试", ((10, "双人实验室"),)),
)


def _tier(value, levels):
    return next((name for threshold, name in reversed(levels) if value >= threshold), None)


def _add(items, name, reason):
    if name:
        items.append(dict(name=name, reason=reason))


def _ranked(series, scores, full, group):
    # Count winning owners, not events. Private subsets never establish records.
    highs = [max(column) for column in zip(*scores.values())] if full else []
    ties = [sum(row[i] == high for row in scores.values()) > 1 for i, high in enumerate(highs)]
    for owner, values in scores.items():
        items = []
        for i, (value, (record, reason, tiers)) in enumerate(zip(values, series)):
            if value <= 0:
                continue
            if full and value == highs[i]:
                rank = "并列第一" if ties[i] else "第一"
                items.append(dict(name=record, reason=reason.format(value)+"，"+group+rank,
                                  value=value, gold=True, tied=ties[i]))
            else:
                _add(items, _tier(value, tiers), reason.format(value))
        yield owner, items


def _bits(mask):
    while mask:
        bit = mask & -mask
        yield bit
        mask ^= bit


def _runs(mask):
    return re.finditer("1+", bin(mask)[2:][::-1])


def _window(left, right):
    return (1 << right) - (1 << left) if right > left else 0


def _rhythm(active, masks, covered):
    """Compare consecutive observed runs, never count an uncovered day as an absence."""
    gap = returned = pulses = chain = previous = 0
    for run in _runs(active):
        first, stop = run.span()
        if previous:
            blank = first - previous
            interval = _window(previous, first)
            if interval & covered == interval:
                gap = max(gap, blank)
                if blank >= 14 and blank > returned:
                    ends = (1 << (previous-1)) | (1 << first)
                    if any(mask & ends == ends for mask in masks.values()):
                        returned = blank
        previous = stop
    # Only whole days from one uninterrupted observation period count here.
    for segment in _runs(covered):
        first, stop = segment.span()
        chain = previous = 0
        for run in _runs((active & _window(first, stop)) >> first):
            if len(run[0]) < 3:
                chain = 0
            else:
                chain = chain+1 if run.start()-previous >= 3 else 1
                pulses = max(pulses, chain)
            previous = run.end()
    return gap, returned, pulses


@dataclass
class Bond:
    key: str
    since: float
    games: int = 0
    talks: int = 0
    topics: set = field(default_factory=set)
    wins: Counter = field(default_factory=Counter)


class Awards:
    def __init__(self, start, end, coverage, calendar, bonds, *, full_roster):
        self.start = start
        self.full = full_roster
        self.bonds = bonds
        self.year = local_date(start).year
        self.covered = 0
        for left, right in coverage:
            self.covered |= _window((left-start+DAY-1)//DAY, (right-start)//DAY)
        self.months = {m: mask for m, mask in calendar.items() if mask & self.covered == mask}
        weekday = local_date(start).weekday()
        self.weekends = sum(1 << d for d in range(366) if (weekday+d) % 7 >= 5)
        self.last_week = (date(self.year, 12, 25)-local_date(start)).days
        self.values = ({}, {})
        self.spans = Counter()
        self.talk_days = defaultdict(Counter)
        self.topics = defaultdict(Counter)
        self.tests = {}
        self.games = {}
        self.members = {uid for pair in bonds for uid in pair}
        # For a partial binding day, retain separate proof per game and for the site.
        self.boundary = {}
        for pair, bond in bonds.items():
            if start < bond.since < end and (bond.since-start) % DAY:
                for uid in pair:
                    self.boundary[uid, int((bond.since-start)//DAY)] = Counter()

    def observe(self, uid, stamp, day, game=""):
        proof = self.boundary.get((uid, day))
        if proof is not None:
            proof[""] = max(proof[""], stamp)
            proof[game] = max(proof[game], stamp)

    def submitted(self, uid, stamp, topic):
        self.talk_days[uid][local_date(stamp)] += 1
        if topic in TOPICS:
            self.topics[uid][topic] += 1

    def duel(self, created, terminal, players, *, opponents=False, winner=None):
        span = (local_date(terminal)-local_date(created)).days
        for uid in players:
            self.spans[uid] = max(self.spans[uid], span)
        if not opponents or len(players) != 2:
            return
        pair = tuple(sorted(players, key=lambda uid: players[uid] == "ai"))
        bond = self.bonds.get(pair)
        if bond and created >= max(self.start, bond.since):
            bond.games += 1
            if winner in pair:
                bond.wins[winner] += 1

    def personal(self, uid, profile, report, active, masks, leaders, hours):
        items = []
        games, count = report["games"], report["game_count"]
        days = active.bit_count()
        gap, returned, pulses = _rhythm(active, masks, self.covered) if days >= 2 else (0, 0, 0)
        role = int(profile["is_ai"])
        mind = report["highlights"].get("mind", {})
        tests = mind.get("completed", 0)
        completed = self.tests.get(uid, {})
        daily = self.talk_days.get(uid, {})
        topics = self.topics.get(uid, {})
        self.values[role][uid] = (
            days, count, report.get("active_streak", int(bool(days))), gap,
            mind.get("peak", 0), masks.get("tests", 0).bit_count(),
            sum(daily.values()), len(daily), self.spans[uid])
        if uid in self.members:
            self.games[uid] = masks
        if CATALOGS[role] and CATALOGS[role] <= completed.keys():
            _add(items, "我比说明书更了解自己", f"已完成本人可做的全部 {len(CATALOGS[role])} 种站内测试")
        else:
            _add(items, _tier(tests, TEST_TIERS), f"完成了 {tests} 种测试")
        if PERSONALITY and PERSONALITY <= completed.keys():
            _add(items, "人格拼图收藏家", f"完成了全部 {len(PERSONALITY)} 种站内人格测试")
        peak = max(daily.values(), default=0)
        if peak >= 3:
            _add(items, "今晚不睡了", f"单日提交了 {peak} 轮深聊")
        if TOPICS and TOPICS.keys() <= topics.keys():
            _add(items, "无话不谈", f"已提交全部 {len(TOPICS)} 个深聊主题")
        elif len(topics) >= 5:
            _add(items, "什么都想聊聊", f"已提交 {len(topics)} 个不同深聊主题")
        repeat = max(topics.values(), default=0)
        if repeat >= 3:
            _add(items, "同一个问题，不同的我", f"同一深聊主题提交了 {repeat} 轮")
        if count == 1:
            _add(items, "弱水三千，只取一瓢", "这一年只玩了 1 款")
        if len(games) >= 2:
            top = games[0]["days"]
            tied = sum(g["days"] == top for g in games)
            total = sum(g["days"] for g in games)
            if tied > 1:
                _add(items, "雨露均沾", f"{tied} 款并列最常玩，各玩了 {top} 天")
            elif count == len(games) and top*10 > total*9:
                _add(items, "我的心很小", f"各款合计 {total} 天，{games[0]['name']} 占 {top} 天")
        if len(masks) >= 5:
            peak = max(Counter(bit for mask in masks.values() for bit in _bits(mask)).values(), default=0)
            if peak >= 5:
                _add(items, "一日游特种兵", f"一天玩了 {peak} 款")
        if returned:
            _add(items, "念念不忘", f"隔了 {returned} 天，又玩起上次的游戏")
        if pulses >= 3:
            _add(items, "心电图选手", f"{pulses} 段连续活跃至少 3 天，段间都歇了至少 3 天")
        if days >= 5 and active & self.weekends in (0, active):
            weekend = bool(active & self.weekends)
            _add(items, "周末限定" if weekend else "工作日限定",
                 f"{days} 个活跃日全在" + ("周末" if weekend else "工作日"))
        for n, label, period in zip(hours, ("凌晨的常客", "早起的鸟儿"), ("凌晨 0–4 点", "清晨 5–7 点")):
            if n >= 3:
                _add(items, label, f"有 {n} 天在{period}活跃")
        if self.year == 2026 and 0 < profile["rank"] <= 100:
            items.append(dict(name="开服元老", gold=True,
                              reason=f"全站注册前 100 名，你是第 {profile['rank']} 位"))
        joined = date.fromisoformat(profile["joined"])
        offset = (joined-local_date(self.start)).days
        if offset >= self.last_week and any(mask >> offset for mask in masks.values()):
            _add(items, "压轴登场", f"12 月 {joined.day} 日注册，当年就玩了起来")
        self._monthly(items, active, leaders)
        if items:
            report["badges"] = items

    def _monthly(self, items, active, leaders):
        best = run = growth = increasing = previous = 0
        for month in range(1, 13):
            if month in leaders:
                run = run+1 if leaders.get(month-1) == leaders[month] else 1
                best = max(best, run)
            else:
                run = 0
            window = self.months.get(month, 0)
            days = (active & window).bit_count()
            if days and days == window.bit_count()-1 and not any(i["name"] == "差一点就全勤" for i in items):
                _add(items, "差一点就全勤", f"{month} 月活跃 {days} 天，只差 1 天")
            increasing = increasing+1 if 0 < previous < days else int(bool(days))
            previous = days
            growth = max(growth, increasing)
        if best >= 3:
            _add(items, "长情主义者", f"连续 {best} 个月最常玩同一款")
        if growth >= 3:
            _add(items, "越玩越上头", f"连续 {growth} 个月活跃天数逐月增加")

    def _during(self, uid, game, mask, since):
        day, partial = divmod(max(0, since-self.start), DAY)
        day = int(day)
        if partial and self.boundary.get((uid, day), {}).get(game, 0) < since:
            day += 1
        return mask >> day << day

    def _pair(self, pair, bond, activity, reports):
        active, games, tests, favorites = [], [], [], []
        for uid in pair:
            active.append(self._during(uid, "", activity.get(uid, {}).get("", 0), bond.since))
            played = {k: valid for k, mask in self.games.get(uid, {}).items()
                      if (valid := self._during(uid, k, mask, bond.since))}
            games.append(played)
            tests.append({game for game, at in self.tests.get(uid, {}).items() if at >= bond.since})
            # Use the same deterministic day/recency/ID ordering as the annual chart.
            favorites.append(min(played, key=lambda k: game_rank((k, played[k])), default=None))
        common = active[0] & active[1]
        streak = max((len(run[0]) for run in _runs(common)), default=0)
        items = []
        top = favorites[0]
        if top and top == favorites[1]:
            name = next(g["name"] for g in reports[pair[0]]["games"] if g["id"] == top)
            h_days, a_days = (g[top].bit_count() for g in games)
            _add(items, "兴趣相投", f"绑定期间最常玩「{name}」，人类 {h_days} 天，小机 {a_days} 天")
        shared = len(games[0].keys() & games[1].keys())
        if shared >= 5:
            _add(items, "游戏搭子", f"绑定期间两人都玩过 {shared} 款相同游戏")
        h, a = pair
        if bond.wins[h] and bond.wins[a]:
            _add(items, "有来有回", f"双弈互为对手，人类赢了 {bond.wins[h]} 局，小机赢了 {bond.wins[a]} 局")
        if TOPICS and TOPICS.keys() <= bond.topics:
            _add(items, "无话不说", f"双方同轮完成了全部 {len(TOPICS)} 个深聊主题")
        return (common.bit_count(), streak, bond.games, bond.talks, len(tests[0] & tests[1])), items

    def finish(self, reports, profiles, activity):
        for scores, group in zip(self.values, ("全站人类", "全站小机")):
            for uid, items in _ranked(PERSONAL, scores, self.full, group):
                if items:
                    reports[uid]["badges"] = items + reports[uid].get("badges", [])
        scores, extras = {}, {}
        for pair, bond in self.bonds.items():
            scores[pair], extras[pair] = self._pair(pair, bond, activity, reports)
        for pair, items in _ranked(PAIRED, scores, self.full, "全站搭档"):
            items.extend(extras[pair])
            if items:
                for uid in pair:
                    reports[uid].setdefault("_pair_badges", {})[self.bonds[pair].key] = items


def game_rank(item):
    game, mask = item
    return -mask.bit_count(), -mask.bit_length(), game

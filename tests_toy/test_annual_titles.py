"""In-memory annual award boundaries, without opening any service databases."""
from datetime import date
import unittest

from cedar_backend import operations_statistics as stats
from scripts import annual_reports as job
from scripts.annual_titles import Awards, Bond

START = stats.midnight(date(2026, 1, 1))
END = stats.midnight(date(2027, 1, 1))
DAY = stats.DAY


def run(length, offset=0):
    return ((1 << length)-1) << offset


def badges(report):
    return {b["name"]: b["reason"] for b in report.get("badges", [])}


def reports(plays, *, full=False, coverage=((START, END),), machines=(), bonds=None,
            observations=(), facts=None, joined="2026-01-01", rank=101, hours=(0, 0)):
    awards = Awards(START, END, coverage, job._calendar(START), bonds or {}, full_roster=full)
    for uid, stamp in observations:
        awards.observe(uid, stamp, (stamp-START)//DAY)
    profiles, result, days = {}, {}, {}
    for uid, games in plays.items():
        days[uid] = dict(games)
        active = 0
        for mask in games.values():
            active |= mask
        days[uid][stats.SITE] = active
        profiles[uid] = dict(is_ai=uid in machines, rank=rank, joined=joined)
        result[uid] = job._report(days[uid], [], job.TITLES, START, facts, awards=awards,
                                  uid=uid, profile=profiles[uid], hours=hours)
    awards.finish(result, profiles, days)
    return result


def personal(games, **kwargs):
    return badges(reports({1: games}, **kwargs)[1])


class TitleTests(unittest.TestCase):
    def test_distinct_days_tiers_and_return(self):
        for n, name in ((10, "常来坐坐"), (30, "熟门熟路"), (60, "这里有我的固定座位"),
                        (7, "一周无休"), (14, "风雨无阻"), (30, "全勤候选人")):
            self.assertNotIn(name, personal({"eco": run(n-1)}))
            self.assertIn(name, personal({"eco": run(n), "bar": run(n)}))
        for n, name in ((14, "久别重逢"), (30, "失踪人口回归"), (60, "闭关结束")):
            self.assertNotIn(name, personal({"eco": 1 | 1 << n}))
            earned = personal({"eco": 1 | 1 << (n+1)})
            self.assertIn(name, earned)
            self.assertIn("念念不忘", earned)
            self.assertNotIn("念念不忘", personal({"eco": 1, "bar": 1 << (n+1)}))
        missing = ((START, START+5*DAY), (START+5*DAY+1, END))
        self.assertNotIn("久别重逢", personal({"eco": 1 | 1 << 15}, coverage=missing))
        pulses = run(3) | run(3, 6) | run(3, 12)
        self.assertIn("心电图选手", personal({"eco": pulses}))
        self.assertNotIn("心电图选手", personal({"eco": pulses}, coverage=missing))
        self.assertNotIn("心电图选手", personal({"eco": pulses | 1 << 3}))

    def test_diversity_preferences_and_personal_tests(self):
        for n, name in ((3,"先玩三样"), (5,"什么都想试试"), (10,"游戏图鉴收藏家"), (20,"游戏厅巡游家")):
            games = {game: 1 for game in list(job.TITLES)[:n]}
            earned = personal(games)
            self.assertIn(name, earned)
            self.assertEqual("一日游特种兵" in earned, n >= 5)
            self.assertIn("雨露均沾", earned)
            games.popitem()
            self.assertNotIn(name, personal(games))
        self.assertIn("弱水三千，只取一瓢", personal({"mbti": 3, "love": 1}))
        self.assertNotIn("我的心很小", personal({"eco": run(9), "bar": 1}))
        self.assertIn("我的心很小", personal({"eco": run(10), "bar": 1}))
        for n, name in ((3,"初识自己"), (10,"自我研究员"), (20,"内心宇宙观测员")):
            earned = personal({"eco": 7, "mbti": 1}, facts=dict(completed=n, peak=min(n, 5)))
            self.assertIn(name, earned)
            self.assertEqual("再测最后一个" in earned, n >= 5)
        self.assertNotIn("把话聊开了", personal({"dt_couple50": 1}))
        self.assertNotIn("把话聊开了", personal({"eco": 1}))
        self.assertNotIn("badges", reports({1: {}}, full=True)[1])

    def test_complete_months_weekdays_and_registration(self):
        oct1 = stats.midnight(date(2026,10,1))
        plays = {"eco": run(1,273) | run(2,304) | run(30,334)}
        earned = personal(plays, coverage=((oct1, END),))
        self.assertTrue({"长情主义者", "差一点就全勤", "越玩越上头"} <= earned.keys())
        partial = personal(plays, coverage=((oct1+1, END-1),))
        self.assertFalse({"越玩越上头","差一点就全勤"} & partial.keys())
        self.assertIn("周末限定", personal({"eco": sum(1 << (2+7*i) for i in range(5))}))
        self.assertIn("工作日限定", personal({"eco": run(5,4)}))
        self.assertIn("开服元老", personal({}, rank=100))
        self.assertNotIn("压轴登场", personal({"eco":run(1,364)}, joined="2026-12-24"))
        self.assertIn("压轴登场", personal({"eco":run(1,364)}, joined="2026-12-25"))
        self.assertIn("凌晨的常客", personal({"eco": 7}, hours=(7,3)))
        self.assertNotIn("早起的鸟儿", personal({"eco": 7}, hours=(7,3)))

    def test_full_records_positive_ties_by_role_replace_only_matching_series(self):
        plays = {1: {"bar": run(10) | run(1,24)}, 2: {"eco": run(10) | run(1,24)},
                 3: {"bar": run(7)}, 4: {"tests": run(7)}, 5: {}}
        records = {"把这里当家了","全场我都熟","打卡比上班还准时","你居然还记得我"}
        result = reports(plays, machines=(4,), full=True)
        for uid in (1, 2):
            self.assertTrue(records <= badges(result[uid]).keys())
            for item in result[uid]["badges"]:
                if item["name"] in records:
                    self.assertTrue(item["gold"] and item["tied"])
                    self.assertIn("并列第一",item["reason"])
            self.assertFalse({"常来坐坐","一周无休","久别重逢"} & badges(result[uid]).keys())
        self.assertIn("一周无休", badges(result[3]))
        self.assertEqual(records & badges(result[4]).keys(), records-{"你居然还记得我"})
        self.assertFalse(badges(result[5]))
        self.assertFalse(records & badges(reports(plays)[1]).keys())

    def test_pair_boundary_streak_ties_and_preview(self):
        for n, label in ((1,None), (7,"老地方见"), (30,"天天见面不嫌多")):
            plays = {1: {"eco":run(n+1)}, 2: {"bar":run(n+1)}, 3: {"duel":run(n+1)}}
            def calculate(full, proof=()):
                bonds = {(1, i): Bond(str(i), START+3600) for i in (2, 3)}
                return reports(plays, full=full, machines=(2,3), bonds=bonds, observations=proof)
            preview = calculate(False, [(1, START+3601), (2, START+3599)])
            if not label:
                self.assertNotIn("_pair_badges", preview[1])
                continue
            pair = preview[1]["_pair_badges"]["2"]
            self.assertEqual(pair[0], dict(name=label,reason=f"有 {n} 天双方都活跃"))
            self.assertEqual(len(pair), 1+int(n >= 7))
            self.assertEqual(preview[2]["_pair_badges"], {"2": pair})
            formal = calculate(True)
            for key in ("2","3"):
                gold = formal[1]["_pair_badges"][key]
                self.assertEqual([b["name"] for b in gold], ["年度最忙搭档", "如胶似漆"])
                self.assertTrue(all(b["gold"] and b["tied"] and b["value"] == n for b in gold))
            one = calculate(True, [(1, START+3601), (2, START+3601)])
            self.assertEqual(one[1]["_pair_badges"]["3"][0]["name"], label)
            self.assertIn(f"{n+1} 天", one[1]["_pair_badges"]["2"][0]["reason"])

    def test_bound_games_do_not_borrow_a_site_day_or_another_pairs_history(self):
        games = dict(eco=run(9), bar=1, duel=2, fishing=4, kline_tea=8, dt_couple50=16)
        bonds = {(1,2): Bond("early", START), (1,3): Bond("late", START+3600)}
        result = reports({uid:games for uid in (1,2,3)}, machines=(2,3), bonds=bonds,
                         observations=[(1, START+4000),(3, START+4000)])
        early, late = [badges(dict(badges=items)) for items in result[1]["_pair_badges"].values()]
        self.assertTrue({"兴趣相投","游戏搭子","形影不离","老地方见"} <= early.keys())
        self.assertIn("5 款", early["游戏搭子"])
        self.assertNotIn("游戏搭子", late)
        self.assertIn("9 天", late["老地方见"])
        self.assertEqual(result[3]["_pair_badges"]["late"], result[1]["_pair_badges"]["late"])

    def test_duel_opponents_cross_day_role_records_and_ties(self):
        import sqlite3
        from contextlib import closing
        from scripts import annual_records
        bonds = {(1,2):Bond("a",START+DAY), (1,3):Bond("b",START+DAY)}
        awards = Awards(START,END,[(START,END)],job._calendar(START),bonds,full_roster=True)
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""
                CREATE TABLE rooms(room_id PRIMARY KEY,created_at,terminal_at,game_type,status,
                                   terminal_reason,winner_player_id,result_json);
                CREATE TABLE room_participants(room_id,player_id TEXT,role,participant_kind,join_status);
            """)
            def game(key, ai, winner, *, mode="gomoku", created=2, end=3, result=None):
                db.execute("INSERT INTO rooms VALUES(?,?,?,?,'finished','game_result',?,?)",
                           (key,f"2026-01-{created:02}T00:00:00Z",f"2026-01-{end:02}T00:00:00Z",mode,winner,result))
                db.execute("INSERT INTO room_participants VALUES(?,'1','human','human','joined')",(key,))
                db.execute("INSERT INTO room_participants VALUES(?,?,'ai','bound_machine','joined')",(key,ai))
            game("A",2,1)
            game("B",2,None,result='{"outcomes_by_player":{"1":{"outcome":"loss"},"2":{"outcome":"win"}}}')
            game("C",3,1)
            game("D",3,None,result='{"tied_player_ids":["1","3"]}')
            game("E",3,3,mode="blackjack")
            game("F",3,3,created=1)
            game("G",3,3)
            db.execute("INSERT INTO room_participants VALUES('G','npc','ai','system_npc','joined')")
            game("H",3,3,mode="guandan")
            game("J",2,2,end=7)
            db.execute("INSERT INTO room_participants VALUES('J','9','human','human','joined')")
            owners = {1:0,2:1,3:1}
            annual_records._duel(db, owners, START, END, lambda *_:None, awards=awards)
        result = {uid:{} for uid in owners}
        for uid, ai in owners.items():
            result[uid] = job._report({}, [], job.TITLES, START, awards=awards, uid=uid,
                profile=dict(is_ai=ai,joined="2026-01-01",rank=200))
        awards.finish(result, {}, {})
        a,b = result[1]["_pair_badges"].values()
        self.assertEqual([item["name"] for item in a], ["相爱相杀","有来有回"])
        self.assertEqual(b, a[:1])
        self.assertTrue(a[0]["tied"] and a[0]["gold"])
        self.assertEqual(a[0]["value"],2)
        for uid in (1,2):
            record = result[uid]["badges"][0]
            self.assertEqual((record["name"],record["value"],record["tied"]),("这局我能打到明年",5,False))
        self.assertFalse(badges(result[3]))

    def test_talk_and_test_records_replace_only_their_own_tier(self):
        from deeptalk.catalog import TOPICS
        awards = Awards(START, END, [(START,END)], job._calendar(START), {}, full_roster=True)
        reports = {}
        for uid, peak in ((1,6),(2,6),(3,5)):
            for topic in list(TOPICS)[:5]:
                awards.submitted(uid, START, topic)
            reports[uid] = job._report({"tests":7,stats.SITE:7}, [], job.TITLES, START,
                dict(completed=10,peak=peak), awards=awards, uid=uid,
                profile=dict(is_ai=False,joined="2026-01-01",rank=101))
        awards.finish(reports, {}, {})
        for uid, report in reports.items():
            earned = badges(report)
            self.assertTrue({"什么都想聊聊","今晚不睡了","灵魂访谈家","年度话痨",
                             "自我研究员","自我探索永无止境"} <= earned.keys())
            self.assertEqual("测试狂魔" in earned,uid != 3)
            self.assertEqual("再测最后一个" in earned,uid == 3)
            self.assertFalse({"初识自己","无话不谈","同一个问题，不同的我"} & earned.keys())
            self.assertTrue(all(b["tied"] for b in report["badges"] if b.get("gold")))

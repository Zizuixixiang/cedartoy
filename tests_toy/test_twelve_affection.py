import itertools
import json
import re
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from scale_test_engine import JsonRpcError
from twelve_affection import content, handler, questions, scoring

BANK = questions.QUESTIONS
TYPES = tuple(scoring.WEIGHTS)
EXAMPLES = json.loads(Path(questions.__file__).with_name("examples.json").read_text(encoding="utf-8"))
REVERSE = {6, 10, 15, 18, 21, 24, 28, 31, 33, 35, 38, 44, 53, 58}


def score(answers):
    return scoring.score_answers(BANK, answers)


def compare(a, b):
    return scoring.build_compare_data("guest:affA", a["primary"], a, "guest:affB", b["primary"], b)


def count_han(text):
    return len(re.findall(r"[一-鿿]", text))


class TwelveAffectionTests(unittest.TestCase):
    def test_question_bank(self):
        self.assertEqual([q["id"] for q in BANK], list(range(1, 61)))
        self.assertEqual(len({q["text"] for q in BANK}), 60)
        self.assertEqual(set(questions.DIMENSIONS), set("ELSPMGUHCDBJ"))
        for start in range(0, 60, 12):
            self.assertCountEqual([q["dimension"] for q in BANK[start:start+12]], questions.DIMENSIONS.keys())
        self.assertEqual({q["id"] for q in BANK if q["reverse"]}, REVERSE)
        for q in BANK:
            self.assertEqual([o["value"] for o in q["options"]], [1, 2, 3, 4, 5])
            self.assertEqual([o["text"] for o in q["options"]], list(questions.OPTIONS))
            self.assertNotIn(questions.DIMENSIONS[q["dimension"]], q["text"])
        self.assertEqual(questions.get_questions("full"), questions.get_questions("full_fast"))
        with self.assertRaises(ValueError):
            questions.get_questions("short")

    def test_hand_scored_mixed_vector(self):
        # Original forward / reversed item response keys. Every dimension has its own level.
        ticks = dict(zip("ELSPMGUHCDBJ", (1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 8, 2)))
        used = Counter()
        answers = []
        for q in BANK:
            d = q["dimension"]
            step = min(4, max(0, ticks[d] - 4 * used[d]))
            used[d] += 1
            answers.append(5 - step if q["id"] in REVERSE else 1 + step)
        r = score(answers)
        self.assertEqual(r["dimensions"], {d: v / 20 for d, v in ticks.items()})
        # Manual substitution into the twelve specified linear combinations.
        self.assertEqual(list(r["scores"].values()), [
            (30+220+510+100)/20, (650+330+20)/20, (935+20+195+50)/20,
            (675+20+340+165)/20, (225+220+20+180)/20, (855+225+160+20)/20,
            (90+225+380+150)/20, (400+450+40)/20, (350+325+165+180)/20,
            (605+100+255+70)/20, (495+175+190+50)/20, (165+260+25)/20,
        ])

    def test_item_direction_and_extremes(self):
        for i, q in enumerate(BANK):
            answers = [3] * 60
            answers[i] = 5
            expected = dict.fromkeys(questions.DIMENSIONS, .5)
            expected[q["dimension"]] = .4 if i + 1 in REVERSE else .6
            self.assertEqual(score(answers)["dimensions"], expected)
        low = score([1] * 60)
        high = score([5] * 60)
        for k, v in low["scores"].items():
            self.assertEqual(v + high["scores"][k], 100)
        for k, weights in scoring.WEIGHTS.items():
            self.assertEqual(sum(map(abs, weights.values())), 100)
            ans = []
            for q in BANK:
                value = 5 if weights.get(q["dimension"], 1) > 0 else 1
                ans.append(6 - value if q["id"] in REVERSE else value)
            self.assertEqual(score(ans)["scores"][k], 100)
            self.assertEqual(score([6-v for v in ans])["scores"][k], 0)

    def test_all_neutral(self):
        r = score([3] * 60)
        self.assertEqual(scoring._dimension_notes(r["dimensions"]), [
            "各维回答都靠近中间档。可以回想最近一次想见面、想独处或想被安慰的时刻，看看当时哪一种愿望最清楚。",
        ])
        self.assertEqual(set(r["scores"].values()), {50})
        self.assertEqual(r["rank_groups"], [list(TYPES)])
        self.assertTrue(r["low_separation"])
        self.assertIsNone(r["primary"])
        self.assertEqual(r["secondary"], [])
        report = scoring.format_result("full", r)
        self.assertIn("十二系同分", report)
        self.assertIn("示例画像", report)
        self.assertNotIn("辅人格", report)
        d = compare(r, r)
        self.assertEqual(d["player_a"]["weights"], dict.fromkeys(TYPES, 1/12))
        average = sum(scoring.get_pair(i, j)["score"] for i in TYPES for j in TYPES) / 144
        self.assertAlmostEqual(d["score"], round(average, 2))
        self.assertIn("十二项都落在中点", scoring.format_compare(d))

    def test_ties_crossing_cutoff_and_close_scores(self):
        r = score([4] + [3]*59)
        self.assertTrue(r["low_separation"])
        self.assertEqual(r["rank_groups"][2], ["电波系", "深海系"])
        self.assertIn("电波系、深海系", scoring.format_result("full", r))
        weights = compare(r, r)["player_a"]["weights"]
        expected = {"重力系": 60*51.5, "轻浮系": 25*51.25, "电波系": 7.5*51, "深海系": 7.5*51}
        for k, v in expected.items():
            self.assertAlmostEqual(weights[k], v/sum(expected.values()))
        self.assertEqual(weights.keys(), expected.keys())
        self.assertEqual(r, score([4] + [3]*59))
        # Two types share second place: (25 + 15) / 2, not 25 for the first declared type.
        r = score([3, 4] + [3]*58)
        w = compare(r, r)["player_a"]["weights"]
        self.assertEqual(w["重力系"], w["守护系"])
        self.assertAlmostEqual(w["重力系"]/w["月光系"], 20*51/(60*52.25))

    def test_all_profiles_and_samples(self):
        self.assertCountEqual(content.PROFILES, TYPES)
        self.assertCountEqual([e["primary"] for e in EXAMPLES], TYPES)
        for e in EXAMPLES:
            r = score(e["answers"])
            main = e["primary"]
            self.assertEqual(r["rank_groups"][0], [main])
            self.assertEqual(r["ranking"][1:3], e["secondary"])
            self.assertEqual([r["scores"][n] for n in r["ranking"][:3]], e["top_scores"])
            profile = content.PROFILES[main]
            self.assertEqual(len(profile.split("\n\n")), 7)
            self.assertTrue(600 <= count_han(profile) <= 900)
            report = scoring.format_result("full", r)
            self.assertIn(profile, report)
            for aux in e["secondary"]:
                self.assertIn(content.SECONDARY_COPY[aux], report)
            for field in ("dimensions", "scores"):
                self.assertEqual(len(r[field]), 12)
            self.assertTrue(all(0 <= s <= 100 for s in r["scores"].values()))
            self.assertTrue(all(0 <= v <= 1 for v in r["dimensions"].values()))
            for term in ("作为AI", "不代表", "不确保", "无法保证", "非专业心理量表", "阴郁系"):
                self.assertNotIn(term, report)

    def test_dimension_notes_show_each_score_out_of_one(self):
        dims = dict.fromkeys(questions.DIMENSIONS, .5)
        dims.update(D=.75, G=.35, H=.70)
        self.assertEqual(scoring._dimension_notes(dims), [
            "情绪敏感 0.75/1｜" + content.DIMENSION_COPY["D"][1],
            "奉献 0.35/1｜" + content.DIMENSION_COPY["G"][0],
            "情绪敏感 0.75/1 × 表达克制 0.70/1　" + content.INTERACTIONS["D", "H"],
        ])

    def test_independence_and_reassurance_can_coexist_in_one_report(self):
        def report_with(high_axes):
            answers = []
            for q in BANK:
                raw = 5 if q["dimension"] in high_axes else 3
                answers.append(6 - raw if q["id"] in REVERSE else raw)
            return scoring.format_result("full", score(answers))

        combined = content.INTERACTIONS["M", "U"]
        self.assertIn(combined, report_with({"M", "U"}))
        self.assertNotIn(combined, report_with({"U"}))
        self.assertNotIn(combined, report_with({"M"}))

    def test_all_pairs_and_recommendations(self):
        pairs = [scoring.get_pair(i, j) for i, j in itertools.combinations_with_replacement(TYPES, 2)]
        self.assertEqual(len(content.PAIRS), len(pairs))
        self.assertEqual(len(pairs), 78)
        for field in ("attraction", "friction", "practice"):
            self.assertEqual(len({p[field] for p in pairs}), 78)
        for p in pairs:
            i, j = p["types"]
            self.assertEqual(p, scoring.get_pair(j, i))
            self.assertTrue(100 <= count_han(p["attraction"] + p["friction"] + p["practice"]) <= 200)
            self.assertEqual(p["score"], sum(p["components"].values()))
            for key, ceiling in (("pace", 40), ("expression", 30), ("repair", 30)):
                self.assertTrue(0 <= p["components"][key] <= ceiling)
        for i in TYPES:
            recs = scoring.recommendations(i)
            scores = sorted(scoring.get_pair(i, j)["score"] for j in TYPES)
            for key, expected in (("best", scores[:-4:-1]), ("hardest", scores[:3])):
                self.assertEqual([r["score"] for r in recs[key]], expected)
                self.assertEqual(len({r["type"] for r in recs[key]}), 3)
                self.assertTrue(all(r["reason"] for r in recs[key]))

    def test_pair_blend_symmetry_and_actual_needs(self):
        rs = [score(e["answers"]) for e in EXAMPLES]
        for a, b in itertools.combinations_with_replacement(rs, 2):
            d, swapped = compare(a, b), compare(b, a)
            self.assertEqual(d["score"], swapped["score"])
            self.assertEqual(d["pair"], swapped["pair"])
            self.assertEqual(len(d["dimension_differences"]), 12)
            self.assertEqual(d["player_a"]["weights"], swapped["player_b"]["weights"])
            for x, y in zip(d["dimension_differences"], swapped["dimension_differences"]):
                self.assertEqual((x["code"], x["a"], x["b"]), (y["code"], y["b"], y["a"]))
            self.assertTrue(0 <= d["score"] <= 100)
        a, b = rs[1], rs[8]
        d = compare(a, b)
        self.assertEqual(d["pair"]["score"], 96)
        self.assertEqual(d["score"], 90.41)
        row = d["dimension_differences"][0]
        self.assertEqual((row["code"], row["a"], row["b"], row["gap"]), ("D", .05, .70, .65))
        self.assertIn(row["practice"], scoring.format_compare(d))
        # A single response can shift the comparison while both primary labels stay the same.
        altered = EXAMPLES[1]["answers"].copy()
        altered[0] = 5 if altered[0] != 5 else 1
        changed = score(altered)
        self.assertEqual(changed["primary"], a["primary"])
        self.assertNotEqual(compare(changed, b)["score"], d["score"])

    def test_shared_and_directional_dimension_notes(self):
        def answer_sheet(values):
            values = iter(values)
            answers = []
            for q in BANK:
                raw = next(values) if q["dimension"] == "E" else 3
                answers.append(6 - raw if q["reverse"] else raw)
            return score(answers)

        middle = "在这一项靠近中间，可结合当时的情境来商量。"
        low, high, practice = content.DIMENSION_COPY["E"]
        # Same comment with different actual scores, including both inclusive boundaries.
        for left, right, a, b, comments in [
            ([4]*5, [4, 4, 4, 3, 3], .75, .65, ["双方　" + high]),
            ([2]*5, [2, 2, 2, 3, 3], .25, .35, ["双方　" + low]),
            ([3]*5, [3, 3, 3, 4, 4], .50, .60, ["双方　" + middle]),
            ([2]*5, [4]*5, .25, .75, ["A　" + low, "B　" + high]),
            ([4]*5, [3]*5, .75, .50, ["A　" + high, "B　" + middle]),
        ]:
            with self.subTest(a=a, b=b):
                data = compare(answer_sheet(left), answer_sheet(right))
                diff = data["dimension_differences"][0]
                self.assertEqual((diff["code"], diff["a"], diff["b"]), ("E", a, b))
                self.assertEqual(data["notes"][0]["paragraphs"], [*comments, practice])
                report = scoring.format_compare(data)
                self.assertIn(f"A {a:.2f} / B {b:.2f}", report)
                self.assertIn("\n".join([*comments, practice]), report)

    def test_invalid_inputs(self):
        for bad in ([], [3]*59, [3]*61, "3"*60, None, {i: 3 for i in range(60)}):
            with self.assertRaises(ValueError):
                score(bad)
        for value in (0, 6, True, False, 1.0, None, "3", [], float("nan")):
            with self.assertRaises(ValueError):
                score([value] + [3]*59)
        with self.assertRaises(ValueError):
            scoring.score_answers(BANK[::-1], [3]*60)
        for name in ("阴郁系", None, []):
            with self.assertRaises(ValueError):
                scoring.get_pair(name, TYPES[0])
        r = score([3]*60)
        for dims in ({}, None, {**r["dimensions"], "E": .125}, {**r["dimensions"], "E": True},
                     {**r["dimensions"], "L": float("nan")}, {**r["dimensions"], "M": 2}):
            with self.assertRaises(ValueError):
                compare(r, {**r, "dimensions": dims})
        with self.assertRaises(ValueError):
            compare(r, {**r, "scores": {}})
        with self.assertRaises(ValueError):
            compare(r, {**r, "primary": TYPES[1]})

    def test_engine_normal_batch_stored_and_compare(self):
        with tempfile.TemporaryDirectory() as tmp, (
            patch.object(handler, "DB_PATH", str(Path(tmp) / "sessions.db"))
        ), patch.object(handler, "ACCOUNT_DB_PATH", str(Path(tmp) / "accounts.db")):
            for index, mode in ((1, "full_fast"), (8, "full")):
                e = EXAMPLES[index]
                args = {"player_id": f"guest:aff{index}"}
                start = handler.twelve_affection_start({**args, "mode": mode})
                self.assertEqual(start.count("参考LAS理论的原创娱乐测评，非专业心理量表"), 1)
                self.assertNotIn("reverse", start)
                if mode == "full_fast":
                    with self.assertRaises(JsonRpcError):
                        handler.twelve_affection_answer_batch({**args, "answers": [5]})
                    for start_at in range(0, 60, 12):
                        reply = handler.twelve_affection_answer_batch({**args, "answers": e["answers"][start_at:start_at+12]})
                else:
                    for value in e["answers"]:
                        reply = handler.twelve_affection_answer({**args, "answer": value})
                self.assertIn(content.PROFILES[e["primary"]], reply)
                stored = handler.twelve_affection_get_result(args)
                self.assertIn(content.PROFILES[e["primary"]], stored)
                self.assertIn("完成时间", stored)
            report = handler.twelve_affection_compare_data({"player_id_a": "guest:aff1", "player_id_b": "guest:aff8"})
            self.assertEqual(report["data"]["score"], 90.41)
            self.assertIn("guest:aff1", report["text"])

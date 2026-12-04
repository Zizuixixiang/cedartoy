import asyncio
import importlib.util
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI


BACKEND_DIR = Path(__file__).resolve().parents[1] / "turtle-soup" / "backend"
auth_utils_stub = types.ModuleType("auth_utils")
auth_utils_stub.current_player = lambda: None
database_stub = types.ModuleType("database")
database_stub.DB_PATH = BACKEND_DIR / "turtle_soup.db"
database_stub.fetch_all = lambda *_args, **_kwargs: []
utils_stub = types.ModuleType("utils")
utils_stub.SQL_NOW = "datetime('now')"
module_spec = importlib.util.spec_from_file_location(
    "cedartoy_test_leaderboard",
    BACKEND_DIR / "routers" / "leaderboard.py",
)
leaderboard = importlib.util.module_from_spec(module_spec)
with patch.dict(
    sys.modules,
    {"auth_utils": auth_utils_stub, "database": database_stub, "utils": utils_stub},
):
    module_spec.loader.exec_module(leaderboard)


class PlatformStatsTests(unittest.TestCase):
    def test_enneagram_results_are_grouped_by_primary_type(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "sessions.db"
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    """
                    CREATE TABLE test_results (
                        player_id TEXT NOT NULL,
                        game TEXT NOT NULL,
                        result_value TEXT,
                        result_detail TEXT,
                        completed_at REAL
                    )
                    """
                )
                conn.executemany(
                    """
                    INSERT INTO test_results
                        (player_id, game, result_value, result_detail, completed_at)
                    VALUES (?, ?, ?, '{}', 0)
                    """,
                    (
                        ("ennea-1", "enneagram", "1"),
                        ("ennea-2", "enneagram", "5"),
                        ("ennea-3", "enneagram", "5"),
                        ("mbti-1", "mbti", "INTJ"),
                    ),
                )

            with patch.object(leaderboard, "SESSIONS_DB_PATH", db_path):
                distributions = leaderboard._test_result_distributions()

        self.assertEqual(
            distributions["enneagram"],
            [
                {"result": "5", "count": 2},
                {"result": "1", "count": 1},
            ],
        )
        self.assertEqual(
            distributions["mbti"],
            [{"result": "INTJ", "count": 1}],
        )

    def _research_distributions(self, records):
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "sessions.db"
            with sqlite3.connect(db_path) as conn:
                conn.execute("""
                    CREATE TABLE test_results (
                        player_id TEXT, game TEXT, result_value TEXT,
                        result_detail TEXT, completed_at REAL
                    )
                """)
                conn.executemany("""
                    INSERT INTO test_results (player_id, game, result_value, result_detail, completed_at)
                    VALUES (?, ?, ?, ?, ?)
                """, records)
            with patch.object(leaderboard, "SESSIONS_DB_PATH", db_path):
                return leaderboard._scored_research_distributions()

    def test_scored_research_has_all_18_and_never_includes_deeptalk(self):
        from deeptalk.catalog import ALIASES

        scales = leaderboard._scored_research_specs()
        self.assertEqual(len(scales), 18)
        self.assertIn("aidep", scales)
        self.assertIn("ipip_adhd", scales)
        self.assertNotIn("deeptalk", scales)
        self.assertFalse(any(game.startswith("dt_") for game in scales))
        self.assertEqual(len(ALIASES), 10)
        # Even research-shaped records must not bring unscored question banks in.
        scores = {key: (lo + hi) / 2 for fields in scales.values()
                  for key, _, lo, hi in fields}
        records = [("guest:deeptalk", game, "research",
                    json.dumps({"scores": scores}), 1)
                   for game in ["deeptalk", *ALIASES, *ALIASES.values()]]
        distributions = self._research_distributions(records)
        self.assertEqual(set(distributions), set(scales) | {"ipip_big_five"})
        self.assertTrue(all(d == {"status": "empty", "dimensions": []}
                            for d in distributions.values()))

    def test_all_scored_research_publish_one_sample_without_private_data(self):
        specs = leaderboard._scored_research_specs()
        records = []
        for game, fields in specs.items():
            scores = {key: lo + (hi - lo) * 0.53 for key, _, lo, hi in fields}
            records.append(("guest:PRIVATE_ID_NEVER_PUBLIC", game, "research", json.dumps({
                "scores": scores, "answers": ["PRIVATE_ANSWER_NEVER_PUBLIC"],
                "owner_name": "PRIVATE_NAME_NEVER_PUBLIC",
                "machine_id": "PRIVATE_MACHINE_NEVER_PUBLIC",
            }), 1))
        stats = self._research_distributions(records)
        for game, fields in specs.items():
            with self.subTest(game=game):
                # Exact public shape prevents IDs, raw scores or extra details leaking.
                self.assertEqual(stats[game], {
                    "status": "ready", "sample_size": 1,
                    "dimensions": [{
                        "label": label,
                        "buckets": [{
                            "result": f"{lo + i * (hi - lo) / 5:.1f}–{lo + (i + 1) * (hi - lo) / 5:.1f}",
                            "count": int(i == 2),
                        } for i in range(5)],
                    } for _, label, lo, hi in fields],
                })
        payload = json.dumps(stats, ensure_ascii=False)
        self.assertNotIn("PRIVATE_", payload)

    def test_scored_research_zero_samples_are_empty(self):
        stats = self._research_distributions([])
        self.assertEqual(len(stats), 19)
        for game, data in stats.items():
            with self.subTest(game=game):
                self.assertEqual(data, {"status": "empty", "dimensions": []})

    def test_scored_research_rejects_invalid_json_and_scores(self):
        specs = leaderboard._scored_research_specs()
        for game in ("bsr", "aidep"):
            fields = specs[game]
            scores = {key: (lo + hi) / 2 for key, _, lo, hi in fields}
            key, _, lo, hi = fields[0]
            invalid = [None, "{bad json", "null", "[]", "{}",
                       '{"scores": null}', '{"scores": []}', '{"scores": {}}']
            invalid.extend(json.dumps({"scores": {**scores, key: value}})
                           for value in (True, "3", None, [], {}, lo - 1, hi + 1,
                                         float("nan"), float("inf"), -float("inf")))
            for raw in invalid:
                with self.subTest(game=game, raw=raw):
                    records = [("guest:invalid", game, "research", raw, 1),
                               ("guest:wrong-kind", game, "something_else",
                                json.dumps({"scores": scores}), 2)]
                    self.assertEqual(self._research_distributions(records)[game],
                                     {"status": "empty", "dimensions": []})

    def test_scored_research_dedupes_slots_using_latest_valid_result(self):
        shapes = leaderboard._scored_research_specs()
        for game in ("bsr", "aidep"):
            with self.subTest(game=game):
                def detail(fraction):
                    return json.dumps({"scores": {
                        key: lo + (hi - lo) * fraction
                        for key, _, lo, hi in shapes[game]
                    }})

                # All five account slots count once; guests remain distinct.
                records = [(player_id, game, "research", detail(0), i)
                           for i, player_id in enumerate(("100", "100:2", "100:3", "100:4", "100:5"))]
                records += [
                    ("100:2", game, "research", detail(1), 10),
                    ("100", game, "research", "{bad json", 12),
                    ("100:5", game, "research", detail(2), 11),
                    ("guest:one", game, "research", detail(0), 1),
                    ("guest:two", game, "research", detail(0.25), 1),
                    ("guest:one", game, "research", detail(0.5), 0),
                ]
                data = self._research_distributions(records)[game]
                self.assertEqual(data["status"], "ready")
                self.assertEqual(data["sample_size"], 3)
                for dimension in data["dimensions"]:
                    self.assertEqual([b["count"] for b in dimension["buckets"]],
                                     [1, 1, 0, 0, 1])

    def test_personality_platform_api(self):
        import httpx
        from open_personality_tests import ipip_big_five
        from twelve_affection import scoring

        app = FastAPI()
        app.include_router(leaderboard.router, prefix="/soup/api")

        async def get_stats():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://fixture") as client:
                response = await client.get("/soup/api/leaderboard/platform-stats")
                response.raise_for_status()
                return response.json()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "sessions.db"
            cache = {}
            with patch.multiple(leaderboard, SESSIONS_DB_PATH=db, DB_PATH=root / "accounts.db",
                                VENDOR_SAVES_DIR=root / "saves", _stats_cache=cache):
                empty = asyncio.run(get_stats())
                typed = ("twelve_affection", "lbti", "fwti", "kuma")
                for game in typed:
                    self.assertEqual(empty["test_result_distributions"][game], [])
                self.assertEqual(empty["research_score_distributions"]["ipip_big_five"],
                                 {"status": "empty", "dimensions": []})
                rows = []

                def add(game, value, detail=None, *, player=None, timestamp=0):
                    rows.append((player or f"guest:PRIVATE{len(rows)}", game, value,
                                 json.dumps(detail), timestamp))

                for answers in ([1] * 60, [4] + [3] * 59, [4] * 60, [3] * 60):
                    detail = scoring.score_answers(scoring.QUESTIONS, answers)
                    add("twelve_affection", detail["result_value"], detail)
                # Older records could store the example profile as result_value.
                add("twelve_affection", detail["ranking"][0], detail)
                add("twelve_affection", "重力系", {"ranking": ["重力系"]})
                add("twelve_affection", "首位并列", {"scores": {"PRIVATE": 5}})
                add("twelve_affection", "首位并列", {"scores": {**detail["scores"], "重力系": True}})

                for game, codes in {"lbti": ("LICK", "SCHRODINGER"),
                                    "fwti": ("CHS", "VOID", "ALL", "MAD", "RAT"),
                                    "kuma": ("INTJ", "INFP")}.items():
                    for code in codes:
                        add(game, code, {"secondary": "LICK", "closest": "CHS",
                                         "tags": ["PRIVATE"], "answers": ["PRIVATE"]})
                    add(game, None)
                    add(game, "PRIVATE")
                add("fwti", "flipFlopper")  # An additional title is not a personality.

                game = "ipip_big_five"
                keys = ipip_big_five.DIMENSIONS
                for value in (10, 17, 18, 25, 26, 33, 34, 41, 42, 50):
                    add(game, "五维得分", {"scores": dict.fromkeys(keys, value)})
                scores = dict(zip(keys, (10, 18, 26, 34, 50)))
                for bad in (None, {}, {**scores, "E": True}, {**scores, "A": 17.5},
                            {**scores, "C": 9}, {**scores, "I": 51}, {**scores, "ES": "10"}):
                    add(game, "五维得分", {"scores": bad})
                add(game, "research", {"scores": scores})
                add(game, "五维得分", {"scores": dict.fromkeys(keys, 50)}, player="123")
                add(game, "五维得分", {"scores": scores}, player="123:2", timestamp=1)
                add(game, "五维得分", {}, player="123:3", timestamp=2)
                with sqlite3.connect(db) as conn:
                    conn.execute("CREATE TABLE test_results (player_id, game, result_value, result_detail, completed_at)")
                    conn.executemany("INSERT INTO test_results VALUES (?,?,?,?,?)", rows)
                    for name, value in [("twelve_affection", "首位并列"), (game, "五维得分")]:
                        conn.execute("INSERT INTO test_results VALUES ('broken', ?, ?, '{', 3)", (name, value))
                self.assertEqual(asyncio.run(get_stats()), empty)  # Production TTL is still honored.
                cache.clear()
                payload = asyncio.run(get_stats())

        self.assertNotIn("PRIVATE", json.dumps(payload))
        distributions = payload["test_result_distributions"]
        self.assertNotIn("ipip_big_five", distributions)
        for name, expected in {
            "twelve_affection": {"浮力系": 1, "重力系": 1, "首位并列": 1, "十二系同分": 2},
            "lbti": {"舔狗型": 1, "薛定谔的暧昧": 1},
            "fwti": {"赛博舔狗": 1, "恋爱绝缘体": 1, "我全都要": 1, "发疯文学家": 1, "鼠鼠恋人": 1},
            "kuma": {"凝视熊": 1, "爱做梦熊": 1},
        }.items():
            self.assertCountEqual(distributions[name], [{"result": k, "count": v} for k, v in expected.items()])
        numeric = payload["research_score_distributions"][game]
        self.assertEqual(numeric["sample_size"], 11)
        self.assertEqual(numeric["status"], "ready")
        self.assertEqual([d["label"] for d in numeric["dimensions"]], [v[0] for v in keys.values()])
        for i, dimension in enumerate(numeric["dimensions"]):
            self.assertEqual(dimension["buckets"], [
                {"result": label, "count": 2 + int(i == j)}
                for j, label in enumerate(("10–17", "18–25", "26–33", "34–41", "42–50"))
            ])

    def _sins_virtues_distributions(self, rows):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "sessions.db"
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    """
                    CREATE TABLE test_results (
                        player_id TEXT NOT NULL,
                        game TEXT NOT NULL,
                        result_value TEXT,
                        result_detail TEXT,
                        completed_at REAL
                    )
                    """
                )
                conn.executemany(
                    """
                    INSERT INTO test_results
                        (player_id, game, result_value, result_detail, completed_at)
                    VALUES (?, 'sins_virtues', ?, ?, 0)
                    """,
                    rows,
                )

            with patch.object(leaderboard, "SESSIONS_DB_PATH", db_path):
                distributions = leaderboard._test_result_distributions()

        return distributions

    def test_sins_and_virtues_use_independent_top_dimension_distributions(self):
        distributions = self._sins_virtues_distributions(
            (
                (
                    "sins-1",
                    "pride_humility",
                    json.dumps(
                        {
                            "top_sins": ["wrath", "pride"],
                            "top_virtues": ["kindness", "humility"],
                        }
                    ),
                ),
                (
                    "sins-2",
                    "lust_chastity",
                    json.dumps(
                        {
                            "top_sins": ["wrath", "lust"],
                            "top_virtues": ["patience", "chastity"],
                        }
                    ),
                ),
            )
        )

        sins = distributions["sins_virtues_sins"]
        virtues = distributions["sins_virtues_virtues"]
        self.assertEqual(sum(item["count"] for item in sins), 2)
        self.assertEqual(sum(item["count"] for item in virtues), 2)
        self.assertEqual({item["result"]: item["count"] for item in sins}["wrath"], 2)
        self.assertEqual(
            {item["result"]: item["count"] for item in virtues},
            {
                "chastity": 0,
                "temperance": 0,
                "generosity": 0,
                "diligence": 0,
                "patience": 1,
                "kindness": 1,
                "humility": 0,
            },
        )
        self.assertNotIn("sins_virtues", distributions)

    def test_sins_virtues_old_scores_use_stable_order_for_ties(self):
        distributions = self._sins_virtues_distributions(
            (
                (
                    "scores-only",
                    "pride_humility",
                    json.dumps(
                        {
                            "scores": {
                                "lust": 90,
                                "gluttony": 90,
                                "chastity": 75,
                                "temperance": 75,
                            }
                        }
                    ),
                ),
            )
        )

        sins = {item["result"]: item["count"] for item in distributions["sins_virtues_sins"]}
        virtues = {
            item["result"]: item["count"]
            for item in distributions["sins_virtues_virtues"]
        }
        self.assertEqual(sins["lust"], 1)
        self.assertEqual(sins["pride"], 0)
        self.assertEqual(virtues["chastity"], 1)
        self.assertEqual(virtues["humility"], 0)

    def test_sins_virtues_old_pair_is_final_compatibility_fallback(self):
        distributions = self._sins_virtues_distributions(
            (
                ("sins-1", "wrath_patience", "{}"),
                ("sins-2", "wrath_patience", "not-json"),
                ("sins-3", "pride_humility", "{}"),
            )
        )

        sins = distributions["sins_virtues_sins"]
        virtues = distributions["sins_virtues_virtues"]
        self.assertEqual(len(sins), 7)
        self.assertEqual(len(virtues), 7)
        self.assertEqual(
            {item["result"]: item["count"] for item in sins},
            {
                "lust": 0,
                "gluttony": 0,
                "greed": 0,
                "sloth": 0,
                "wrath": 2,
                "envy": 0,
                "pride": 1,
            },
        )
        self.assertEqual(
            {item["result"]: item["count"] for item in virtues}["patience"], 2
        )
        self.assertEqual(
            {item["result"]: item["count"] for item in virtues}["humility"], 1
        )


if __name__ == "__main__":
    unittest.main()

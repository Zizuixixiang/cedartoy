"""Ticket 60. Exercise the reviewed text on a disposable WAL database."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from scripts import fix_turtle_puzzle_review as migration


ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "scripts/turtle_puzzle_4_patch.json"
FIXTURE = ROOT / "tests_toy/fixtures/turtle_puzzle_4_before.json"


class Puzzle4Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "soup.db"
        self.backup = self.db_path.with_name("snapshot.db")
        self.db = sqlite3.connect(self.db_path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE puzzles(id INTEGER PRIMARY KEY, title, surface, answer, enabled, tags);
            CREATE TABLE rooms(id TEXT PRIMARY KEY, puzzle_id, surface, answer);
            CREATE TABLE game_logs(id INTEGER PRIMARY KEY, room_id, judgment);
            CREATE TABLE judge_audit_logs(game_log_id, score, missing_core_count);
            INSERT INTO puzzles VALUES (5, '另一题', '面', '底', 1, '黑汤');
            INSERT INTO game_logs VALUES (1, 'old-room', 'yes');
            INSERT INTO judge_audit_logs VALUES (1, 100, 0);
        """)
        self.row = json.loads(FIXTURE.read_text())
        self.db.execute("INSERT INTO puzzles VALUES (:id,:title,:surface,:answer,:enabled,:tags)", self.row)
        self.db.execute("INSERT INTO rooms VALUES ('old-room',4,:surface,:answer)", self.row)
        self.db.commit()

    def migrate(self):
        return migration.migrate(self.db_path, self.backup, PATCH)

    def test_exact_update_private_preimage_and_repeat(self):
        self.assertEqual(migration.fingerprint(*(self.row[k] for k in ("title", "surface", "answer"))),
                         "fbe36c26e4800bfe0e93c12f9e5ba615526693c727757c962c124b59c0cc3be5")
        original = list(self.db.iterdump())
        self.assertEqual(self.migrate(), [4])
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.migrate(), [])
        with closing(sqlite3.connect(self.backup)) as before:
            self.assertEqual(before.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(list(before.iterdump()), original)
            answer, = self.db.execute("SELECT answer FROM puzzles WHERE id=4").fetchone()
            before.execute("UPDATE puzzles SET answer=? WHERE id=4", (answer,))
            self.assertEqual(list(self.db.iterdump()), list(before.iterdump()))

    def test_drift_fails_before_snapshot(self):
        self.db.execute("UPDATE puzzles SET answer=answer || '另修' WHERE id=4")
        self.db.commit()
        before = list(self.db.iterdump())
        with self.assertRaisesRegex(ValueError, "Source text changed"):
            self.migrate()
        self.assertFalse(self.backup.exists())
        self.assertEqual(list(self.db.iterdump()), before)

    async def test_evidence_sent_to_ask_and_guess(self):
        # Intercept the model boundary. These assertions concern evidence and
        # scoring bounds, not the verdict an actual model would volunteer.
        with patch.object(sys, "path", [str(ROOT / "turtle-soup/backend"), *sys.path]):
            import judge
        self.migrate()
        surface, answer = self.db.execute("SELECT surface,answer FROM puzzles WHERE id=4").fetchone()
        public, _ = answer.split("【隐藏后台设定】")
        self.assertEqual(judge.public_answer_from_full_answer(answer), public.strip())
        probes = [
            ("村里的女人是复制来的吗", "按汤面中被关的女人判是"),
            ("村里的男人是复制来的吗", "按这次玉佩事件判不是"),
            ("村里人全死光，是自杀或互相残杀吗？", "村民死于丈夫复制体复仇"),
            ("他们自杀／互杀，是因为知道了“自己都是复制品”这个真相？", "才这样做，均判不是"),
            ("村民具体是怎么遇害的？", "具体行凶手段未交代，判无关"),
            ("能查明村里每个人祖先的来历吗？", "每个原住民的身世均未交代"),
        ]
        with (patch.object(judge, "fetch_one", AsyncMock(return_value=None)),
              patch.object(judge, "_chat_validated", AsyncMock(return_value="无关")) as ask):
            for question, evidence in probes:
                with self.subTest(question=question):
                    await judge.judge_ask(surface, answer, question)
                    prompt = ask.await_args.args[0][-1]["content"]
                    self.assertIn(evidence, prompt)
                    self.assertTrue(prompt.endswith("【本次唯一需要判定的问题】\n" + question))

        conditions = judge._extract_core_conditions(answer)
        self.assertEqual(len(conditions), 5)
        for rule, evidence in zip(conditions, ("本体死亡", "丈夫及其复制体的尸体",
                                  "妻子复制体的白骨", "1993年妈妈真死", "匣子是空的"), strict=True):
            self.assertIn(evidence, rule)
        self.assertNotIn("裁判边界", "\n".join(conditions))
        guess = "妻子复制体死在花园，妈妈在1993年假死，后来嫁给儿子。村民因为发现都是复制品而自杀。"
        # Even an inconsistent 100 from the transport is capped once the two
        # contradicted criteria have been identified as missing.
        reply = json.dumps(dict(success=True, score=100, missing_core_count=2,
                                core_checks=[{"id": i, "passed": i not in (2, 4)} for i in range(1, 6)]))
        with (patch.object(judge, "fetch_one", AsyncMock(return_value=None)),
              patch.object(judge, "_chat", AsyncMock(return_value=reply)) as chat):
            result = await judge.judge_guess(surface, answer, guess)
            prompt = chat.await_args.args[0][-1]["content"]
            criteria, submitted = prompt.split("core_conditions：\n")[1].split("\n玩家猜测：")
            self.assertIn("把死者说成妻子或妻子的复制体，此项不通过", criteria)
            self.assertIn("假死后又嫁给儿子，均与闭环矛盾，此项不通过", criteria)
            self.assertEqual(submitted, guess)
            self.assertFalse(result["success"])
            self.assertEqual(result["score"], 59)
            self.assertEqual(result["missing_core_count"], 2)
            self.assertNotIn("error", result)

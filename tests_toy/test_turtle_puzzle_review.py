"""Migration tests and read-only contract checks on a migrated disposable copy."""
from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from scripts import fix_turtle_puzzle_review as migration


class MigrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "trial.db"
        self.backup = self.source.with_name("before.db")
        self.manifest = self.source.with_suffix(".json")
        self.db = sqlite3.connect(self.source)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE puzzles(id INTEGER PRIMARY KEY, title, surface, answer, enabled, tags);
            INSERT INTO puzzles VALUES (1, '甲', '旧面', '旧底', 1, '保留'),
                                       (2, '乙', '旧面', '旧底', 1, '保留'),
                                       (3, '丙', '旧面', '旧底', 0, '保留');
            CREATE TABLE rooms(id INTEGER PRIMARY KEY, puzzle_id, answer);
            INSERT INTO rooms VALUES (1, 1, '旧快照');
        """)
        self.items = []
        for pid, title in [(1, "甲"), (2, "乙")]:
            self.items.append({
                "id": pid, "title": title,
                "before_sha256": migration.fingerprint(title, "旧面", "旧底"),
                "after_sha256": migration.fingerprint(title, "新题面", "新底"),
                "edits": [
                    {"field": "surface", "offset": 0, "old": "旧", "new": "新题"},
                    {"field": "answer", "offset": 0, "old": "旧", "new": "新"},
                ],
            })
        self.manifest.write_text(json.dumps(self.items))
        override = patch.object(migration, "PATCH", self.manifest)
        override.start()
        self.addCleanup(override.stop)

    def migrate(self):
        return migration.migrate(self.source, self.backup)

    def test_snapshot_and_idempotence(self):
        original = list(self.db.iterdump())
        self.assertEqual(self.migrate(), [1, 2])
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.backup)) as before:
            self.assertEqual(before.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(list(before.iterdump()), original)
            before.execute("UPDATE puzzles SET surface='新题面', answer='新底' WHERE id IN (1,2)")
            self.assertEqual(list(self.db.iterdump()), list(before.iterdump()))
        mtime = self.backup.stat().st_mtime_ns
        self.assertEqual(self.migrate(), [])
        self.assertEqual(self.backup.stat().st_mtime_ns, mtime)

    def test_unexpected_row_aborts_whole_batch(self):
        for update in ("answer='其他'", "surface='其他'", "title='其他'", "enabled=0"):
            with self.subTest(update=update):
                self.db.execute(f"UPDATE puzzles SET {update} WHERE id=2")
                self.db.commit()
                original = list(self.db.iterdump())
                with self.assertRaises(ValueError):
                    self.migrate()
                self.assertFalse(self.backup.exists())
                self.assertEqual(original, list(self.db.iterdump()))
                self.db.execute("UPDATE puzzles SET title='乙', surface='旧面', answer='旧底', enabled=1 WHERE id=2")
                self.db.commit()

    def test_patch_validation(self):
        for key, bad in [("offset", 3), ("old", "其他"), ("field", "enabled"), ("new", "不符")]:
            with self.subTest(key=key):
                edit = self.items[1]["edits"][0]
                with patch.dict(edit, {key: bad}), self.assertRaises(ValueError):
                    migration.pending_changes(self.db, self.items)
        for pid in (1, 68, 72, 999):
            with self.subTest(pid=pid), patch.dict(self.items[1], id=pid), self.assertRaises(ValueError):
                migration.pending_changes(self.db, self.items)

    def test_existing_backup_is_preserved(self):
        self.backup.write_bytes(b"existing")
        original = list(self.db.iterdump())
        with self.assertRaises(FileExistsError):
            self.migrate()
        self.assertEqual(list(self.db.iterdump()), original)
        self.assertEqual(self.backup.read_bytes(), b"existing")

    def test_partial_update_failure_rolls_back(self):
        self.db.executescript("""
            CREATE TRIGGER reject_second AFTER UPDATE ON puzzles WHEN NEW.id=2
            BEGIN SELECT RAISE(FAIL, 'reject second'); END;
        """)
        original = list(self.db.iterdump())
        with self.assertRaisesRegex(sqlite3.IntegrityError, "reject second"):
            self.migrate()
        self.assertEqual(list(self.db.iterdump()), original)
        with closing(sqlite3.connect(self.backup)) as before:
            self.assertEqual(list(before.iterdump()), original)

    def test_trigger_cannot_change_room_snapshot(self):
        self.db.executescript("""
            CREATE TRIGGER rewrite_room AFTER UPDATE ON puzzles
            BEGIN UPDATE rooms SET answer=NEW.answer WHERE puzzle_id=NEW.id; END;
        """)
        original = list(self.db.iterdump())
        with self.assertRaises(sqlite3.DatabaseError):
            self.migrate()
        self.assertEqual(list(self.db.iterdump()), original)


# These are sample player inputs and independently selected evidence fragments.
# They verify what reaches the model boundary without asking a model to grade itself.
PROBES = {
    # id: question, evidence in full answer, guess, expected extracted criterion fragment
    1: ("十岁前的爸爸是继父吗？", "10岁前的“爸爸”是继父", "原来的爸爸是继父，后来照顾我的是亲生父亲，小乖是弟弟。", "母亲和继父"),
    4: ("能断定留在花园的是本体吗？", "故事没有区分", "妻子穿越后成了我的妈妈，留在花园的人想阻止复制。", "不要求断定死者就是本体"),
    5: ("搬家后只能是停药导致失眠吗？", "没有确定唯一原因", "房东下药后把我当妈妈，搬家后我也可能是不习惯失去陪伴。", "停药或失去陪伴"),
    6: ("吹生日蜡烛和现实有关吗？", "驱邪蜡烛", "我以为在过生日，实际吹灭了保命蜡烛，此前的几个月是幻觉。", "保命蜡烛"),
    8: ("女孩其实在一口棺材里吗？", "女孩被关在棺材里", "地下的棺材缺氧，医生骗了怀孕的女孩，盒子里还有她的孩子。", "棺材里缺氧"),
    9: ("我称作爸爸的人是我的儿子吗？", "爸爸”其实是老人的“儿子", "老人把对面阳台当作电视，把儿子叫作爸爸，未能看懂被困者的求救。", "爸爸”真实的身份"),
    13: ("窃听的人知道哥哥是死胎吗？", "并不知道他是死胎", "母女知道哥哥是死胎，外人只听到了哥哥；追问他下落的人暴露了监听。", "哥哥”根本不存在"),
    16: ("我闭着眼睛问，返航会把怪物引向地球吗？", "把怪物引回人类的地球", "博士降维后成了纸上的字，怪物在船上；停止观测才能发现另一层真相。", "停止观测"),
    20: ("有证据证明双方肉身穿越吗？", "没有另写肉身穿越", "旧手机让我和未来的自己通信，小笙知道弟弟的遭遇。", "跨时空通话"),
    63: ("现场的侄子其实是老大吗？", "现场以侄子身份出现的人才是高老大", "为遗产行凶的是老大，他伪装成侄子，现场使人误以为老大也死了。", "改貌对象和过程不能由现场确定"),
    85: ("名字是用倒过来的声音表达的吗？", "分段倒读还要听谐音", "求救信将话分段倒读，伪装成导游的本地人名字读作李峰。", "同音姓名也可"),
    102: ("数学式在表达爱意吗？", "(x² + y² − 1)³ = x²y³", "这是一封情书，即使地球毁灭，我也会一直爱你。", "不强求原文未提供的逐符号推导"),
    104: ("这些证词能证明只有老三说谎吗？", "不能证明只有他一人说谎", "老二的尸体随公交车离开，幸存者利用连体的秘密假死，独吞赃款。", "无需认定唯一说谎者"),
    111: ("口供中有掩饰也可能是四人共谋吗？", "口供混有掩饰", "四人各自分工，电梯显示的楼层与真正到达的楼层不同。", "指出四人共谋"),
    112: ("第十条红字也是反话吗？", "第2、4、6、8、10条固定为反话", "皇后每三年换皮，王子带走的是披着白雪皮的皇后。", "披白雪皮的皇后尸体"),
    117: ("一定能指出从外机到屋内的路径吗？", "具体通路未交代", "黑点是芝麻，后来出现的头发也来自外机上的女孩，住户于是搬走。", "后来的头发也来自外机上的女孩"),
    123: ("第一条中的每一句都要在现实成立吗？", "不要求整条每句话都属实", "动物园是昏迷后的梦，第一条提到真实禁令，规则使我逃避现实。", "园区主要是昏迷梦境"),
    130: ("只凭李月喊爸爸能确定她生父吗？", "不能单独证实她的生父", "孙阳的名义父亲和生父不同，李月父系未定，答案也不能唯一。", "无法推出唯一对象"),
    143: ("当年被当成人贩子的人是孩子的亲生父母吗？", "把亲生父母误认成人贩子", "孩子听信了假故事，把亲生父母错认成人贩子，至死不知真相。", "这是“替罪”的核心"),
}


@unittest.skipUnless(os.environ.get("TURTLE_PUZZLE_REVIEW_DB"), "requires a migrated disposable copy")
class PuzzleContractTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(os.environ["TURTLE_PUZZLE_REVIEW_DB"]).resolve(strict=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            cls.rows = {pid: (surface, answer) for pid, surface, answer in db.execute(
                "SELECT id, surface, answer FROM puzzles WHERE enabled=1"
            )}
        backend = str(Path(__file__).resolve().parents[1] / "turtle-soup" / "backend")
        with patch.object(sys, "path", [backend, *sys.path]):
            import judge
        cls.judge = judge

    def test_all_public_answers_and_conditions(self):
        self.assertEqual(set(self.rows), set(range(1, 161)) - {3, 14, 23})
        for pid, (_, answer) in self.rows.items():
            with self.subTest(pid=pid):
                public, hidden = answer.split("【隐藏后台设定】")
                self.assertTrue(public.strip())
                self.assertEqual(self.judge.public_answer_from_full_answer(answer), public.strip())
                self.assertNotRegex(public, "通关判定|致命错误检查|裁判专用|【线索公布】|海龟汤 S[23] 赛季")
                self.assertEqual(hidden.count("【通关判定条件】"), 1)
                rules = hidden.split("【通关判定条件】")[1]
                rules = re.split(r"\n【", rules, maxsplit=1)[0]
                numbered = re.findall(r"^\s*(\d+)[.、]", rules, re.M)
                extracted = self.judge._extract_core_conditions(answer)
                self.assertTrue(extracted)
                self.assertEqual([int(x) for x in numbered], list(range(1, len(extracted) + 1)))
                self.assertNotRegex("\n".join(extracted), "裁判边界|致命错误|专属提示线索池|【线索公布】|特殊机制适配")
        self.assertEqual(len(self.judge._extract_core_conditions(self.rows[143][1])), 5)
        self.assertEqual(re.findall(r"\[\[红\|(\d+)", self.rows[112][0]), ["2", "4", "6", "8", "10"])

    async def test_clue_whitelists(self):
        questions = {
            8: ["女孩在棺材里吗？"],
            9: ["我在看电视吗？", "公主是想求救吗？", "我告诉爸爸了吗？", "公主吃东西了吗？",
                "小矮人是宠物吗？", "公主睡着了吗？", "爸爸答应陪我了吗？", "公主变成巫婆了吗？",
                "爸爸其实是儿子吗？", "我的称呼有问题吗？"],
        }
        for pid, triggers in questions.items():
            surface, answer = self.rows[pid]
            clues = re.findall(r"【线索公布】\s*(.*?)\s*【线索公布结束】", answer, flags=re.S)
            self.assertEqual(len(set(clues)), len(triggers))
            self.assertEqual(answer.count("【线索公布】"), len(triggers))
            with ExitStack() as mocks:
                for name in ("_get_judge_prompt", "_get_judge_prompt_clue"):
                    mocks.enter_context(patch.object(self.judge, name, AsyncMock(return_value="stub")))
                reply = mocks.enter_context(patch.object(self.judge, "_chat_validated", AsyncMock()))
                for question, clue in zip([*triggers, "今天下雨吗？"], [*clues, "XXXX"], strict=True):
                    reply.return_value = "是\n【线索公布】" + clue
                    result = await self.judge.judge_ask(surface, answer, question)
                    self.assertEqual(result["clue"], clue if clue in clues else None)
                self.assertNotIn("XXXX", clues)

    async def test_ask_and_guess_inputs(self):
        # No real verdict is produced. Check the exact evidence and player text
        # even for questions where the correct response would be negative.
        with ExitStack() as mocks:
            for name in ("_get_judge_prompt", "_get_judge_prompt_clue", "_get_judge_prompt_guess"):
                mocks.enter_context(patch.object(self.judge, name, AsyncMock(return_value="stub")))
            ask = mocks.enter_context(patch.object(self.judge, "_chat_validated", AsyncMock(return_value="无关")))
            guess = mocks.enter_context(patch.object(self.judge, "_chat", AsyncMock(return_value="{}")))
            for pid, (question, evidence, submitted, criterion) in PROBES.items():
                with self.subTest(pid=pid):
                    surface, answer = self.rows[pid]
                    await self.judge.judge_ask(surface, answer, question)
                    ask_input = ask.await_args.args[0][-1]["content"]
                    self.assertIn(evidence, ask_input)
                    self.assertTrue(ask_input.endswith("【本次唯一需要判定的问题】\n" + question))
                    guess.reset_mock()
                    await self.judge.judge_guess(surface, answer, submitted)
                    guess.assert_awaited_once()
                    guess_input = guess.await_args.args[0][-1]["content"]
                    extracted, actual = guess_input.split("core_conditions：\n")[1].split("\n玩家猜测：")
                    self.assertIn(criterion, extracted)
                    self.assertEqual(actual, submitted)

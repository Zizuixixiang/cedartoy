"""Correct the private judge notes for puzzle 68 after a consistent SQLite backup."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3


SURFACE = "我最近胃肠感冒，一夜没睡，无意中发现了哥哥和嫂子的秘密。我大惊失色，于是杀死了妻子。"
PUBLIC = (
    "我是一个喜欢吃人的异食癖女孩，男朋友也有同样爱好，还患有人格分裂——他的正常人格不知道异食癖人格的存在。"
    "为了和他在一起，我接近他的异食癖人格，谎称自己也有双重人格，他觉得我们很般配，于是我们在一起了。"
    "然而这天，他因胃肠感冒呕吐时发现了人的指甲，晚上便假装切换成异食癖人格，发现了我们的秘密和我的欺骗，愤怒地将我杀死。"
)
PREFIX = PUBLIC + "\n\n【隐藏后台设定】（仅供裁判AI读取验证，绝不对外输出）\n【核心设定与诡计拆解】\n"
SUFFIX = """

【致命错误检查（一票否决）】
1. 把女孩的双重人格当真，或把男友两个人格拆成真实的两兄弟。

裁判边界：未被原文说明的额外细节，按“原文未交代/不重要”处理；原文已标注的推测或矛盾不得擅自补成确定事实。"""

OLD_ANSWER = PREFIX + """1. 汤底由喜欢食人的女孩说明，她的男友也有食人嗜好且有人格分裂。
2. 男友正常人格不知道异食癖人格的存在；女孩为与他在一起，谎称自己也有双重人格。
3. 男友肠胃感冒呕吐出人的指甲，假装切换到异食癖人格，查出食人秘密和女孩的欺骗。
4. 汤面发现秘密并杀妻的一方对应男友；哥哥嫂子的称谓须结合人格误认理解，不能另添真实兄嫂作案。

【通关判定条件】
1. 指出男友的两个人格与食人行为，正常人格原先不知情。
2. 指出女孩同样食人，但双重人格是为迎合男友而说的谎。
3. 解释人的指甲使男友发现异常，假切人格揭穿秘密并杀死女孩。""" + SUFFIX

NEW_ANSWER = PREFIX + """1. 汤面“我”是男方的正常人格，“哥哥”是同一男方身体里的异食癖人格。食人的是“哥哥”。正常人格起初不知道这另一人格的存在及其食人行为，不能据共用身体断言正常人格也食人。
2. 公开汤底“我”是被杀的女方，即妻子。她也食人，知道男方另一人格及其食人行为。为了和他在一起，她谎称自己也有双重人格。“嫂子”就是她假扮的第二人格，与妻子是同一女性身体。女方并无第二人格。
3. “哥哥”和“嫂子”分别指男方异食癖人格和女方扮演的身份，是两个不同的人，都不是被吃的人肉食材。
4. 男方正常人格胃肠感冒，呕吐时发现人的指甲，当晚假装切换成“哥哥”，查出食人秘密和妻子的谎言，愤而杀妻。指甲随“哥哥”食人进入共用身体是合理解释。指甲属于谁、具体来源及进入过程均未交代，不作确定事实，也不要求玩家补全。

【通关判定条件】
按玩家采用的叙述视角核对以下三项。用汤面“我”讲述时，“我呕吐、发现秘密并杀妻”与原文一致，第三人称或从女方视角等价复述也可。
1. 汤面“我”和“哥哥”是男方的两个人格，食人行为归于“哥哥”，正常人格原先不知情。把正常人格也说成食人者是此项的实质错误。
2. 妻子也食人且知情，为迎合男方谎称自己有第二人格“嫂子”。只认出妻子和嫂子是同一女性，仍漏掉假称双重人格的欺骗，应按缺失计分。
3. 正常人格因呕吐时发现人的指甲起疑，假装切换人格查出秘密和欺骗，愤而杀妻。按这条因果链核对，无需说明指甲的具体来历。""" + SUFFIX


def migrate(db_path: Path, backup_path: Path) -> bool:
    uri = db_path.resolve().as_uri()
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT title, surface, enabled, answer FROM puzzles WHERE id = 68").fetchone()
        if row is None or row[:3] != ("秘密", SURFACE, 1):
            raise ValueError("Unexpected puzzle 68 identity, surface or enabled state")
        if row[3] == NEW_ANSWER:
            return False
        if row[3] != OLD_ANSWER:
            raise ValueError("Unexpected puzzle 68 answer")

        # Reserve the file privately: the snapshot contains the entire database.
        os.close(os.open(backup_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        try:
            # A separate reader sees the committed preimage while BEGIN IMMEDIATE
            # prevents another writer from changing it before our update.
            with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as source:
                with closing(sqlite3.connect(backup_path)) as snapshot:
                    source.backup(snapshot)
        except BaseException:
            backup_path.unlink()
            raise
        db.execute("UPDATE puzzles SET answer = ? WHERE id = 68", (NEW_ANSWER,))
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--backup", required=True, type=Path, help="New SQLite snapshot path")
    args = parser.parse_args()
    if migrate(args.db, args.backup):
        print(f"Updated puzzle 68. Backup: {args.backup}")
    else:
        print("Puzzle 68 already corrected.")


if __name__ == "__main__":
    main()

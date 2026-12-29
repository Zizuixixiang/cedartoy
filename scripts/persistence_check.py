#!/usr/bin/env python3
"""一键持久化回归脚本：文件存档游戏与量表游戏的三步跨进程测试。

对每个游戏执行：
  ① 独立子进程 new 开局
  ② 另一独立子进程执行一条改状态指令
  ③ 再一独立子进程查询状态，断言变更跨进程保留
每步之后核对该游戏声明的存档文件全部存在且 JSON 可解析。

- 测试身份统一 guest:regcheck（一次性 id，跑前跑后均清理并校验为 0）。
- 每步都是全新 python3 子进程，模拟生产的一命令一进程模型。
- 任一 FAIL 退出码非 0。
- 不碰 git、不重启服务、不修改任何业务代码。

新游戏接入时：在 GAMES 配置表加一条（参见 docs/GAME_ONBOARDING_CHECKLIST.md），
指令与断言关键词参考 audit_persistence_report.md / final_acceptance_report.md 中实测用例。

用法：python3 scripts/persistence_check.py
雨林求生（仅临时存档）：python3 scripts/persistence_check.py --jungle
Memoria 第三关休息（仅临时存档、独立 runner 进程）：
  python3 scripts/persistence_check.py --memoria
花园与猫咪（仅临时 JSON/便签库，支持 GARDEN_CAT_ENGINE_ROOT/GARDEN_TEST_PYTHON）：
  python3 scripts/persistence_check.py --garden-cat
双弈大富翁（仅临时SQLite，不运行上述文件存档清理）：
  python3 scripts/persistence_check.py --duel-monopoly
炸飞机/卡卡颂（仅临时SQLite）：
  DUEL_TEST_PYTHON=<已有解释器> python3 scripts/persistence_check.py --duel-bomb-plane
  DUEL_TEST_PYTHON=<已有解释器> python3 scripts/persistence_check.py --duel-carcassonne
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAVE_ROOT = ROOT / "data" / "vendor_saves"
PLAYER_ID = "guest:regcheck"
STEP_TIMEOUT = 60

# ---------------------------------------------------------------------------
# 配置表：每个游戏的三步指令与断言关键词（均来自昨晚审计/验收实测用例）。
# 字段说明：
#   game         vendor_cmd_adapter 模块名，同时是 data/vendor_saves/ 下目录名
#   label        汇总表显示名（memoria 按关卡拆成多条）
#   new_args     ① 开局 play() 参数（统一带 confirm=true，避免残档拦截）
#   mutate_args  ② 改状态指令
#   query_args   ③ 状态查询指令
#   mutate_expect / query_expect  对应步骤输出必须包含的关键词列表
#   save_files   每步之后必须存在且可 json.loads 的存档文件（相对玩家存档目录）
# ---------------------------------------------------------------------------
GAMES = [
    {
        "game": "wake", "label": "wake",
        "new_args": {"action": "new", "params": {"confirm": True}},
        "mutate_args": {"action": "opening"},
        "mutate_expect": ["send_message"],
        "query_args": {"action": "resume"},
        "query_expect": ["[resume]"],
        "save_files": ["save.json"],
    },
    {
        "game": "jungle", "label": "jungle",
        "new_args": {"action": "new", "command": "tourist", "confirm": True},
        "mutate_args": {"action": "cmd", "command": "wait 1"},
        "mutate_expect": ["09:00", "tourist"],
        "query_args": {"action": "status"},
        "query_expect": ["09:00", "tourist"],
        "save_files": ["save.json"],
    },
    {
        "game": "candle", "label": "candle",
        "new_args": {"action": "start", "confirm": True},
        "mutate_args": {"action": "next"},
        "mutate_expect": ["第 2 幕"],
        "query_args": {"action": "status"},
        "query_expect": ["第 2 / 13 幕"],
        "save_files": ["candle_save.json"],
    },
    {
        "game": "nowhere", "label": "nowhere",
        "new_args": {"action": "open_door", "to": "北京", "cotraveler": "0", "confirm": True},
        "mutate_args": {"action": "say", "text": "跨进程乌有乡持久化检查"},
        "mutate_expect": [],
        "query_args": {"action": "quotes"},
        "query_expect": ["跨进程乌有乡持久化检查"],
        "save_files": ["save.json"],
    },
    {
        "game": "ai_life",
        "label": "ai_life",
        "new_args": {
            "action": "start_game",
            "seed": 42,
            "confirm": "true",
        },
        "mutate_args": {
            "action": "submit_action",
            "decision_id": "childhood_pick_1:0",
            "game_action": {"card_id": "C03"},
        },
        "mutate_expect": ["\"ok\": true", "childhood_pick_2"],
        "query_args": {"action": "current_decision"},
        "query_expect": ["childhood_pick_2", "childhood_pick_2:1"],
        "save_files": ["save.json"],
    },
    {
        "game": "bar",
        "label": "bar-full",
        "new_args": {"action": "new", "version": "full", "seed": 12345, "confirm": "true"},
        "mutate_args": {"action": "cmd", "command": "setup \"持久化酒馆\" like=sweet avoid=bitter"},
        "mutate_expect": ["持久化酒馆"],
        "query_args": {"action": "summary"},
        "query_expect": ["持久化酒馆", "资金460点"],
        "save_files": ["selection.json", "bar_save.json"],
    },
    {
        "game": "bar",
        "label": "bar-lite",
        "new_args": {"action": "new", "version": "lite", "seed": 54321, "cash": 600, "confirm": "true"},
        "mutate_args": {
            "action": "call",
            "function": "spend",
            "arguments": {"amount": 25, "reason": "持久化检查"},
        },
        "mutate_expect": ["575", "持久化检查"],
        "query_args": {"action": "summary"},
        "query_expect": ["\"cash\": 575", "\"shift\": 0"],
        "save_files": ["selection.json", "bar_lite_save.json"],
    },
    {
        "kind": "scale",
        "game": "love",
        "label": "love",
        "new_args": {"action": "love_start", "mode": "full_fast"},
        "mutate_args": {"action": "love_answer_batch", "answers": [1] * 30},
        "mutate_expect": ["爱之语测试完成", "五维分数"],
        "query_args": {"action": "love_get_result"},
        "query_expect": ["爱之语历史结果", "主语言"],
        "save_files": [],
    },
    {
        "kind": "scale",
        "game": "ecr",
        "label": "ecr",
        "new_args": {"action": "ecr_start", "mode": "full_fast"},
        "mutate_args": {"action": "ecr_answer_batch", "answers": [4] * 36},
        "mutate_expect": ["依恋类型测试完成", "回避均分 A：4.00", "焦虑均分 B：4.00"],
        "query_args": {"action": "ecr_get_result"},
        "query_expect": ["依恋类型历史结果", "Brennan, Clark & Shaver (1998)"],
        "save_files": [],
    },
    {
        "kind": "scale",
        "game": "humanity",
        "label": "humanity",
        "new_args": {"action": "humanity_start", "mode": "full_fast"},
        "mutate_args": {"action": "humanity_answer_batch", "answers": [1] * 20},
        "mutate_expect": ["人类浓度检测完成", "人类浓度"],
        "query_args": {"action": "humanity_get_result"},
        "query_expect": ["人类浓度历史结果", "仅供娱乐"],
        "save_files": [],
    },
    {
        "game": "memoria",
        "label": "memoria-L1",
        "new_args": {"action": "new", "level": "1", "confirm": "true"},
        "mutate_args": {"action": "cmd", "level": "1", "command": "go 厨房"},
        "mutate_expect": ["厨房"],
        "query_args": {"action": "cmd", "level": "1", "command": "status"},
        "query_expect": ["厨房"],
        "save_files": ["level1/detective_save.json", "progress.json"],
    },
    {
        "game": "memoria",
        "label": "memoria-L2",
        "new_args": {"action": "new", "level": "2", "difficulty": "normal", "confirm": "true"},
        "mutate_args": {"action": "cmd", "level": "2", "command": "go 餐车"},
        "mutate_expect": ["餐车"],
        "query_args": {"action": "cmd", "level": "2", "command": "status"},
        "query_expect": ["餐车"],
        "save_files": ["level2/detective_save_l2.json", "progress.json"],
    },
    {
        "game": "arcade",
        "label": "arcade",
        "new_args": {"action": "new", "confirm": "true"},
        "mutate_args": {"action": "cmd", "command": "slots help"},
        "mutate_expect": [],
        "query_args": {"action": "cmd", "command": "help"},
        "query_expect": ["slots"],
        "save_files": [
            "arcade_save.json",
            "slots_save.json",
            "blackjack_save.json",
            "roulette_save.json",
        ],
    },
    {
        "game": "burger",
        "label": "burger",
        "new_args": {"action": "new", "confirm": "true"},
        "mutate_args": {"action": "cmd", "command": "difficulty 忙碌"},
        "mutate_expect": ["忙碌"],
        "query_args": {"action": "cmd", "command": "status"},
        "query_expect": ["忙碌"],
        "save_files": ["save.json"],
    },
    {
        "game": "fishing",
        "label": "fishing",
        "new_args": {"action": "new", "seed": 12345, "confirm": "true"},
        "mutate_args": {"action": "cmd", "command": "cast 1"},
        "mutate_expect": [],
        "query_args": {"action": "cmd", "command": "status"},
        "query_expect": ["总抛竿 1"],
        "save_files": ["fishing_save.json"],
    },
    {
        "game": "crucible_echoes",
        "label": "crucible_echoes",
        "new_args": {"action": "new", "seed": 42, "difficulty": 1, "confirm": "true"},
        "mutate_args": {"action": "spin"},
        "mutate_expect": ["\"spin\": 1", "\"decision\""],
        "query_args": {"action": "state"},
        "query_expect": ["\"spin\": 1", "\"seed\": 42"],
        "save_files": ["state.json"],
    },
    {
        "game": "forest",
        "label": "forest",
        "new_args": {"action": "new", "confirm": "true"},
        "mutate_args": {"action": "start", "line": 1},
        "mutate_expect": ["韩塞尔", "当前场景ID"],
        "query_args": {"action": "status"},
        "query_expect": ["韩塞尔", "今日完成角色线：0 次"],
        "save_files": ["forest_save.json"],
    },
    {
        "game": "leek",
        "label": "leek",
        "new_args": {"action": "new", "seed": 12345, "confirm": "true"},
        "mutate_args": {"action": "cmd", "command": "wait 1"},
        "mutate_expect": [],
        "query_args": {"action": "cmd", "command": "status"},
        "query_expect": ["第 2 天"],
        "save_files": ["leek_save.json"],
    },
    {
        "game": "market",
        "label": "market",
        "new_args": {"action": "new", "seed": 12345, "confirm": "true"},
        "mutate_args": {"action": "cmd", "command": "记得 她爱吃土豆"},
        "mutate_expect": ["她爱吃土豆"],
        "query_args": {"action": "cmd", "command": "口味"},
        "query_expect": ["她爱吃土豆"],
        "save_files": ["market_save.json"],
    },
    {
        "game": "imitator_td",
        "label": "imitator_td",
        "new_args": {"action": "new", "level": 1, "seed": "regcheck", "confirm": "true"},
        "mutate_args": {"action": "cmd", "command": "note regcheckmarker"},
        "mutate_expect": ["复盘"],
        "query_args": {"action": "cmd", "command": "note"},
        "query_expect": ["regcheckmarker"],
        "save_files": [
            "random_imitator_td_save.json",
            "random_imitator_td_records.json",
        ],
    },
]

# 每步在全新解释器进程中调用 vendor_cmd_adapter.<game>.play()，
# 与生产的一命令一子进程模型一致；本进程不复用任何游戏状态。
STEP_RUNNER = r"""
import importlib
import json
import sys

payload = json.load(sys.stdin)
sys.path.insert(0, payload["root"])
from pathlib import Path
from vendor_cmd_adapter import base
base.SAVE_ROOT = Path(payload["save_root"])
mod = importlib.import_module("vendor_cmd_adapter." + payload["game"])
result = mod.play(payload["args"])
text = result.get("text") if isinstance(result, dict) else None
if not isinstance(text, str):
    text = json.dumps(result, ensure_ascii=False)
print(json.dumps({"text": text}, ensure_ascii=False))
"""

SCALE_STEP_RUNNER = r"""
import importlib
import json
import sys

payload = json.load(sys.stdin)
sys.path.insert(0, payload["root"])
handler = importlib.import_module(payload["game"] + ".handler")
args = dict(payload["args"])
action = args.pop("action")
args["player_id"] = payload["player_id"]
text = getattr(handler, action)(args)
print(json.dumps({"text": text}, ensure_ascii=False))
"""


class StepError(Exception):
    pass


def run_step(game, args, kind="vendor"):
    """在独立子进程里执行一次 play()，返回输出文本。"""
    full_args = dict(args)
    full_args["player_id"] = PLAYER_ID
    payload_data = {"root": str(ROOT), "save_root": str(SAVE_ROOT), "game": game, "args": full_args}
    runner = STEP_RUNNER
    if kind == "scale":
        payload_data["player_id"] = PLAYER_ID
        payload_data["args"].pop("player_id", None)
        runner = SCALE_STEP_RUNNER
    payload = json.dumps(payload_data, ensure_ascii=False)
    proc = subprocess.run(
        [sys.executable, "-c", runner],
        input=payload,
        text=True,
        capture_output=True,
        timeout=STEP_TIMEOUT,
        cwd=str(ROOT),
    )
    if proc.returncode != 0:
        raise StepError((proc.stderr or proc.stdout or "").strip()[-800:] or "子进程非零退出")
    try:
        return json.loads(proc.stdout)["text"]
    except (json.JSONDecodeError, KeyError) as exc:
        raise StepError(f"子进程输出无法解析: {exc}: {proc.stdout[:200]!r}")


def check_saves(game, save_files, step_name):
    """核对声明的存档文件全部存在且可解析为 JSON。"""
    player_dir = SAVE_ROOT / game / PLAYER_ID
    for rel in save_files:
        path = player_dir / rel
        if not path.exists():
            raise StepError(f"[{step_name}] 存档缺失: {path}")
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StepError(f"[{step_name}] 存档不可解析: {path}: {exc}")


def check_scale_save(game, step_name):
    db_path = ROOT / "data" / "sessions.db"
    if not db_path.exists():
        raise StepError(f"[{step_name}] SQLite 存档缺失: {db_path.relative_to(ROOT)}")
    with sqlite3.connect(db_path) as conn:
        session = conn.execute(
            "SELECT 1 FROM test_sessions WHERE player_id = ? AND game = ?",
            (PLAYER_ID, game),
        ).fetchone()
        result = conn.execute(
            "SELECT 1 FROM test_results WHERE player_id = ? AND game = ?",
            (PLAYER_ID, game),
        ).fetchone()
    expected = session if step_name == "new" else result
    if expected is None:
        table = "test_sessions" if step_name == "new" else "test_results"
        raise StepError(f"[{step_name}] SQLite 未找到 {table} 中的 {game} 测试身份")


def check_keywords(text, keywords, step_name):
    for kw in keywords:
        if kw not in text:
            raise StepError(f"[{step_name}] 输出缺少关键词 {kw!r}，实际输出（截断）: {text[:300]!r}")


def run_case(case):
    game = case["game"]
    kind = case.get("kind", "vendor")
    for step_name, args_key, expect_key in (
        ("new", "new_args", None),
        ("mutate", "mutate_args", "mutate_expect"),
        ("query", "query_args", "query_expect"),
    ):
        text = run_step(game, case[args_key], kind)
        if expect_key:
            check_keywords(text, case[expect_key], step_name)
        if kind == "scale":
            check_scale_save(game, step_name)
        else:
            check_saves(game, case["save_files"], step_name)


def cleanup():
    """删除本次测试身份的全部存档目录，返回残留目录列表（应为空）。"""
    for game in sorted({c["game"] for c in GAMES} - {"wake"}):
        target = SAVE_ROOT / game / PLAYER_ID
        if target.exists():
            shutil.rmtree(target)
    db_path = ROOT / "data" / "sessions.db"
    scale_residue = []
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for table in ("test_sessions", "test_results"):
                try:
                    conn.execute(
                        f"DELETE FROM {table} WHERE player_id = ? AND game IN ('love', 'ecr', 'humanity')",
                        (PLAYER_ID,),
                    )
                except sqlite3.OperationalError as exc:
                    if "no such table" not in str(exc).lower():
                        raise
            conn.commit()
            for table in ("test_sessions", "test_results"):
                try:
                    count = conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE player_id = ? AND game IN ('love', 'ecr', 'humanity')",
                        (PLAYER_ID,),
                    ).fetchone()[0]
                except sqlite3.OperationalError:
                    count = 0
                if count:
                    scale_residue.append(f"data/sessions.db:{table}×{count}")
    return [str(p.relative_to(ROOT)) for p in SAVE_ROOT.glob(f"*/{PLAYER_ID}")] + scale_residue


def main():
    print(f"持久化回归 | 身份 {PLAYER_ID} | 存档根 {SAVE_ROOT.relative_to(ROOT)}")
    residue = cleanup()
    if residue:
        print(f"预清理失败，残留: {residue}")
        return 1

    results = []
    try:
        for case in GAMES:
            try:
                if case["game"] == "wake":
                    # Run history intentionally survives deletion, so isolate its index as well.
                    proc = subprocess.run([sys.executable, __file__, "--wake"], capture_output=True, text=True)
                    if proc.returncode:
                        raise StepError(proc.stderr[-800:])
                else:
                    run_case(case)
                results.append((case["label"], True, ""))
                print(f"  PASS  {case['label']}")
            except (StepError, subprocess.TimeoutExpired) as exc:
                results.append((case["label"], False, str(exc)))
                print(f"  FAIL  {case['label']}: {exc}")
    finally:
        residue = cleanup()

    print("\n===== 汇总 =====")
    for label, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL':4}  {label}" + (f"  ({detail[:120]})" if detail else ""))
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} PASS")

    if residue:
        print(f"清理校验失败，残留目录: {residue}")
        return 1
    print(f"清理校验：{PLAYER_ID} 存档目录残留 0")
    return 1 if failed else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--memoria"]:
        sys.exit(subprocess.call([
            sys.executable, "-m", "unittest",
            "tests_toy.test_memoria_rest_persistence", "-v",
        ], cwd=ROOT))
    if sys.argv[1:] == ["--garden-cat"]:
        engine = Path(os.environ.get("GARDEN_CAT_ENGINE_ROOT", ROOT / "vendor" / "Garden-Cat-Engine"))
        python = os.environ.get("GARDEN_TEST_PYTHON", str(engine / ".venv/bin/python"))
        # Garden has its own JSON store and append-only notes. These regressions
        # isolate both, verify cold-process migration, and never run guest cleanup
        # against the platform's real save root.
        sys.exit(subprocess.call([
            python, "-m", "pytest", "-q",
            "tests/test_cedartoy_upgrade.py::test_pre_upgrade_copy_growth_idempotence_and_cross_process",
            "tests/test_cedartoy_upgrade.py::test_identity_confirmation_notes_and_import_round_trip",
            "tests/test_cedartoy_upgrade.py::test_batch_failed_disk_write_does_not_leak_into_cache_or_next_save",
            "tests/test_cedartoy_upgrade.py::test_concurrent_batches_and_views_keep_every_purchase",
            "tests/test_rollback_save_compat.py",
        ], cwd=engine, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}))
    if sys.argv[1:] == ["--autochess"]:
        # Existing vendor chain, all rooms and wallets under its TemporaryDirectory.
        sys.exit(subprocess.call([
            os.environ.get("AUTOCHESS_TEST_NODE", "node"), "--import", "tsx", "test/cedartoy-persistence.ts",
        ], cwd=ROOT / "vendor" / "autochess"))
    if sys.argv[1:] == ["--kline-tea"]:
        if not all(os.getenv(key) for key in ("KLINE_TEST_SOURCE", "KLINE_TEST_NODE")):
            sys.exit("需要隔离网络、KLINE_TEST_SOURCE 和 KLINE_TEST_NODE，见 docs/KLINE_TEA.md")
        sys.exit(subprocess.call([
            sys.executable, "-m", "unittest", "-v",
            "tests_toy.test_kline_tea.Integration.test_rounds_persistence",
        ], cwd=ROOT))
    if sys.argv[1:] == ["--shared-craft"]:
        # Bound account rooms cannot use the legacy guest runner. This targeted
        # chain creates disposable accounts and all stores under TemporaryDirectory.
        sys.exit(subprocess.call([
            os.environ.get("SHARED_CRAFT_TEST_PYTHON", sys.executable), "-m", "unittest",
            "tests_toy.test_shared_craft.SharedCraftTests.test_restart_and_cross_process_concurrency",
            "-v",
        ], cwd=ROOT))
    if sys.argv[1:] in (["--candle"], ["--jungle"], ["--wake"]):
        game = sys.argv[1][2:]
        with tempfile.TemporaryDirectory(prefix=f"{game}-persistence-") as temp:
            SAVE_ROOT = Path(temp) / "vendor_saves"
            os.environ["SESSIONS_DB"] = str(Path(temp) / "sessions.db")
            run_case(next(case for case in GAMES if case["game"] == game))
        print(f"PASS {game}: 三个独立进程，临时存档已清理")
        sys.exit(0)
    if sys.argv[1:] == ["--deeptalk"]:
        from check_deeptalk_persistence import main as deeptalk_main
        sys.exit(deeptalk_main())
    if sys.argv[1:] == ["--personality-tests"]:
        sys.exit(subprocess.call([sys.executable, "-B", "-m", "unittest",
                                  "tests_toy.test_personality_integration.ColdProcessTests"], cwd=ROOT))
    if sys.argv[1:] == ["--research-scales"]:
        from check_research_scale_persistence import main as research_main
        sys.exit(research_main())
    if sys.argv[1:] in (["--duel-bomb-plane"], ["--duel-carcassonne"], ["--duel-ka-wu-xing"], ["--duel-liars-bar"]):
        duel = Path(os.environ.get("DUEL_TEST_ROOT", str(ROOT / "vendor" / "duel")))
        python = os.environ.get("DUEL_TEST_PYTHON", str(duel / ".venv" / "bin" / "python"))
        test = {
            "--duel-liars-bar": "tests.test_liars_bar.Rooms.test_cross_process_restore_and_challenge",
            "--duel-ka-wu-xing": "tests.test_ka_wu_xing.KaWuXingIntegrationTests",
            "--duel-bomb-plane": "tests.test_bomb_plane.BombPlaneRooms.test_cross_process_restore_and_resign_reveal",
            "--duel-carcassonne": "tests.test_carcassonne_integration.CarcassonneIntegration.test_cross_process_persistence_same_deck_and_next_move",
        }[sys.argv[1]]
        sys.exit(subprocess.call([
            python if Path(python).exists() else sys.executable, "-m", "unittest", "-v", test,
        ], cwd=duel))
    if sys.argv[1:] == ["--nowhere"]:
        STEP_TIMEOUT = 180
        # Same three independent-process chain, but entirely temporary storage.
        with tempfile.TemporaryDirectory(prefix="nowhere-persistence-") as temp:
            SAVE_ROOT = Path(temp) / "vendor_saves"
            os.environ["NOWHERE_SAVE_ROOT"] = str(SAVE_ROOT / "nowhere")
            os.environ["NOWHERE_SHARED_DB"] = str(Path(temp) / "shared.db")
            case = next(case for case in GAMES if case["game"] == "nowhere")
            try:
                run_case(case)
                print("PASS nowhere: 三个独立进程，临时存档已清理")
            except (StepError, subprocess.TimeoutExpired) as exc:
                print(f"FAIL nowhere: {exc}")
                sys.exit(1)
        sys.exit(0)
    if sys.argv[1:] == ["--duel-monopoly"]:
        duel = ROOT / "vendor" / "duel"
        python = duel / ".venv" / "bin" / "python"
        sys.exit(subprocess.call([
            str(python) if python.exists() else sys.executable, "-m", "unittest", "-v",
            "tests.test_monopoly_integration.MonopolyIntegrationTests.test_cross_process_restore_preserves_roll_property_auction_and_sequence",
            "tests.test_monopoly_integration.MonopolyIntegrationTests.test_event_payments_and_nonturn_debt_survive_restore_without_double_collection",
            "tests.test_monopoly_integration.MonopolyIntegrationTests.test_build_sell_mortgage_redeem_and_consensual_trade_are_persisted",
        ], cwd=duel))
    if sys.argv[1:]:
        sys.exit("用法：persistence_check.py [--memoria|--garden-cat|--autochess|--duel-monopoly|--duel-bomb-plane|--duel-carcassonne|--duel-ka-wu-xing|--duel-liars-bar|--nowhere|--jungle|--wake|--candle|--deeptalk|--research-scales|--personality-tests|--shared-craft|--kline-tea]")
    sys.exit(main())

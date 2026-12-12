"""Run the upstream CLI in v0.37 client compatibility mode on a private working copy. Only the parent publishes saves."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import game_activity
import jungle_analytics
from save_locks import save_directory_locks
from . import base
from .base import VendorCmdError, parse_import_save_data, require_player_id, require_save_confirm

ENGINE = base.ROOT_DIR / "vendor/Jungle-Survival-AI/jungle.py"
SAVE_NAME = "save.json"
SAVE_FILES = {SAVE_NAME: SAVE_NAME}
MODES = frozenset(jungle_analytics.MODES)
READ_ONLY = set("""
    difficulties difficulty armor filter_status water_quality tool_uses skills storage carry_rules sites
    ground harvestables building item blueprints locations containers season help crops plots
    animal_food animals status food_values food_timers bag map recipes inspect hygiene resources look
""".split())

# Only positional game values go to argparse. The engine decides item availability,
# placement, recipes, time limits and other rules from the current game state.
ITEM = r"[a-z][a-z0-9_]*"
INDEX = r"[0-9]+"
NUMBER = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
DIRECTION = r"[NSEWnsew]"
ARGUMENTS = {}
for names, pattern in (
    ("recover save_checkpoint avoid strike_hazard take_mud deposit_mud drop_mud descend shower "
     "mix bricks charcoal smelt compost_collect stretch_frog swim wash fish queen ants "
     "colonize honey clean breed checktrap tie_animal carry_animal pen_animal drop_animal", ""),
    ("building item unequip_armor knock_coconut fuel smoke start_dry eat_rack collect_job "
     "collect_trap seed dry_seed compost_add fill_insects craft eat drink cook_slot cook "
     "capture leaf_pile feed", ITEM),
    ("collect_seed light boil dry torch fight food_values", rf"(?:{ITEM})?"),
    ("mixwater fill_trough water_animals", rf"(?:{ITEM}|{INDEX}(?: {NUMBER})?)"),
    # The second numeric value is an amount at a mud filter, or a receiver ID at an ordinary filter.
    ("filter_water", rf"(?:{ITEM}|{INDEX}(?: {NUMBER}| (?:{INDEX}|load)(?: {NUMBER})?)?)?"),
    ("draw_water", rf"(?:{ITEM}|(?:collector|mud_filter) {INDEX}(?: {NUMBER})?)?"),
    ("hunt", rf"(?:scout|turtle|status|approach|track|knife|leave|(?:shoot|axe)(?: {ITEM})?)?"),
    ("blueprints", r"(?:locked)?"),
    ("shelter", rf"(?:outside|{INDEX})"),
    ("take_container empty_container drink_container remove_stump cancel_blueprint climb cross "
     "mount_torch elevator collect_cooked eat_cooked collect_nest pet whistle untie_animal", INDEX),
    ("extinguish harvest", rf"(?:{INDEX}|{ITEM})?"),
    ("till", rf"(?:{INDEX})?"),
    ("place_container", rf"(?:{ITEM}|{INDEX})(?: (?:fire|bag|ground(?: {INDEX})?))?"),
    ("fill_container", rf"{INDEX} river"),
    ("pour", rf"{INDEX} {INDEX}(?: {NUMBER})?"),
    ("soup treat", rf"{INDEX} {ITEM}"),
    ("wait", NUMBER),
    ("sleep", rf"(?:{NUMBER}|until [0-9]{{1,2}}:[0-9]{{1,2}})"),
    ("equip_armor", rf"{ITEM} {ITEM}"),
    ("pickup drop", rf"{ITEM}(?: (?:ground|{INDEX})(?: {INDEX})?)?"),
    ("clear", rf"{INDEX}(?: {ITEM})?"),
    ("butcher chop arm_trap", rf"{ITEM}(?: {ITEM})?"),
    ("demolish", rf"{INDEX} {ITEM}(?: {ITEM})?"),
    ("fire", "remains"),
    ("water_plot", rf"(?:{INDEX}(?: (?:{INDEX}|water|unsafe_water|dirty_water))?)?"),
    ("fertilize", rf"(?:{INDEX}(?: {ITEM})?)?"),
    ("pottery", "(?:bowl|big_bowl|bottle|pot|jar|ceramic_pot|ceramic_jar)"),
    ("gather", rf"(?:larva {INDEX}|{ITEM})"),
    ("gate", "(?:open|close)"),
    ("move", rf"{DIRECTION}(?: (?:sled|(?:careful|normal|run)(?: {INDEX})?))?"),
    ("build", rf"{ITEM}(?: (?:stage|blueprint)(?: {INDEX})?|{INDEX}(?: (?:stage|blueprint))?)?"),
    ("fill", "(?:river|rain)?"),
    ("flee", rf"(?:{DIRECTION})?"),
    ("name_animal", rf"{INDEX} [\w -]+"),
    ("plant", rf"(?:{ITEM}(?: {INDEX})?)?"),
    ("stash retrieve", rf"{ITEM}(?: {ITEM}(?: {INDEX})?)?"),
):
    ARGUMENTS.update(dict.fromkeys(names.split(), pattern))
for name in READ_ONLY:
    ARGUMENTS.setdefault(name, "")


def _command(arguments):
    action = arguments.get("action", "status")
    if not isinstance(action, str):
        raise VendorCmdError("action 须为游戏动作名")
    allowed = {"action", "player_id"}
    if action in ("new", "cmd"):
        allowed.update(("command", "confirm"))
    if action == "new":
        allowed.add("difficulty")
    if action == "import":
        allowed.update(("save_data", "confirm"))
    if arguments.keys() - allowed:
        raise VendorCmdError("此操作含不支持的参数，请查看 jungle Guide")
    command = arguments.get("command", "")
    if not isinstance(command, str) or len(command) > 256:
        raise VendorCmdError("无效的雨林命令")
    if command and not command.isprintable():
        raise VendorCmdError("每次仅支持一行命令")
    words = command.split()
    if action == "cmd":
        if not words:
            raise VendorCmdError("cmd 需要 command")
        action, *words = words
        if action in ("import", "export"):
            raise VendorCmdError("存档操作请使用独立 action")
    elif action == "new" and "difficulty" in arguments:
        if words or not isinstance(arguments["difficulty"], str):
            raise VendorCmdError("请用 command 或 difficulty 指定开局难度")
        words = [arguments["difficulty"]]
    if action == "new":
        mode, *settings = words or ["welcome"]
        if mode not in MODES or (settings and mode != "custom"):
            raise VendorCmdError("无效开局设置，请查看 difficulties")
        for setting in settings:
            if not re.fullmatch(r"(?:nutrition=(?:0|\.5|0\.5|1|1\.5)|(?:sanity|tribes|predators|environment|permadeath)=[01])", setting):
                raise VendorCmdError("无效 custom 设置，请查看 difficulties")
        return action, [mode, *settings]
    if action not in ("export", "import"):
        pattern = ARGUMENTS.get(action)
        if pattern is None or not re.fullmatch(pattern, " ".join(words)) or any(w.startswith("-") for w in words):
            raise VendorCmdError("未知命令或参数格式错误，请查看 help")
    return action, words


def _path(player):
    return base.SAVE_ROOT / "jungle" / require_player_id(player) / SAVE_NAME


def _validate(state):
    numbers = (float, int)
    fields = {
        int: ("seed", "turn", "x", "y"), numbers: ("time", "dirt", "parasites", "fever"),
        dict: ("stats", "bag", "camps", "used"), list: ("seen", "wounds"),
        bool: ("dead",), str: ("weather",),
    }
    if not isinstance(state, dict):
        raise VendorCmdError("雨林存档结构无效")
    for kind, keys in fields.items():
        types = kind if isinstance(kind, tuple) else (kind,)
        if any(type(state.get(k)) not in types for k in keys):
            raise VendorCmdError("雨林存档结构无效")
    if any(type(state["stats"].get(k)) not in numbers for k in
           ("health", "carb", "fat", "protein", "water", "energy", "sanity")):
        raise VendorCmdError("雨林角色数值无效")
    if any(not isinstance(items, list) or any(type(v) not in numbers for v in items)
           for items in state["bag"].values()):
        raise VendorCmdError("雨林背包数据无效")
    mode = state.get("difficulty", "welcome")
    if not isinstance(mode, str) or mode not in MODES or "enemy" not in state:
        raise VendorCmdError("雨林存档缺少有效难度或遭遇状态")
    if "difficulty_settings" in state:
        settings = state["difficulty_settings"]
        if (not isinstance(settings, dict) or type(settings.get("nutrition")) not in numbers
                or settings["nutrition"] not in (0, .5, 1, 1.5)
                or any(type(settings.get(k)) is not bool for k in
                       ("sanity", "tribes", "predators", "environment", "permadeath"))):
            raise VendorCmdError("雨林难度设置无效")
    if not all(isinstance(v, dict) for v in state["camps"].values()) or not all(
        isinstance(w, dict) and isinstance(w.get("type"), str) for w in state["wounds"]
    ):
        raise VendorCmdError("雨林营地或伤势数据无效")
    checkpoint = state.get("checkpoint")
    if checkpoint is not None:
        if not isinstance(checkpoint, dict) or "checkpoint" in checkpoint:
            raise VendorCmdError("雨林复活点无效")
        _validate(checkpoint)


def _load(path):
    if path.stat().st_size > base.MAX_IMPORT_SAVE_BYTES:
        raise VendorCmdError("雨林存档超过大小限制")
    data = parse_import_save_data(path.read_text(encoding="utf-8"))
    _validate(data)
    return data


def _cli(work, action, words):
    # Isolated stdlib Python, no inherited environment, stdin or descriptors.
    # Limit resources even for malformed imported saves consumed by the engine.
    env = {"LANG": "C.UTF-8", "JUNGLE_LEGACY_V037": "1"}
    if jungle_analytics.collecting():
        env["CEDARTOY_JUNGLE_TELEMETRY"] = "1"
    with tempfile.TemporaryFile(dir=work) as out, tempfile.TemporaryFile(dir=work) as err:
        proc = subprocess.run(
            ["/usr/bin/prlimit", "--as=268435456", "--cpu=6", "--fsize=33554432", "--",
             sys.executable, "-ISB", str(ENGINE), "--save", SAVE_NAME, "--", action, *words],
            cwd=work, env=env, stdin=subprocess.DEVNULL,
            stdout=out, stderr=err, timeout=10,
        )
        if err.tell() or proc.returncode not in (0, 1):
            raise VendorCmdError("雨林引擎执行失败，请检查命令和存档")
        out.seek(0)
        output = out.read().decode("utf-8").rstrip()
    if proc.returncode:
        raise VendorCmdError(output or "雨林引擎拒绝此命令")
    return output


@contextmanager
def _workspace(directory):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with tempfile.TemporaryDirectory(dir=directory, prefix=".jungle-") as work:
            yield work
    finally:
        # A failed first open must leave the slot available for guest claims.
        if not any(directory.iterdir()):
            directory.rmdir()


def _hunt_query(words, state):
    if words == ["status"]:
        return True
    # Repeating either scout command on the same tile only displays the current prey.
    if words in (["scout"], ["turtle"]):
        prey = state.get("hunt_active")
        return bool(prey and prey["coord"] == f"{state['x']},{state['y']}")
    return False


def _transaction(arguments, path, action, words):
    # Refuse filesystem aliases before opening the slot or creating a lock.
    if any(p.is_symlink() for p in (path.parent.parent, path.parent, path)):
        raise VendorCmdError("存档路径无效")
    with save_directory_locks(path.parent):
        if action == "difficulties":
            with tempfile.TemporaryDirectory() as work:
                game_activity.observe_change(False, False)
                return _cli(work, action, words)
        exists = path.exists()
        if exists:
            if not path.is_file():
                raise VendorCmdError("雨林存档无法读取，已保留原档")
            try:
                state = _load(path)
            except (VendorCmdError, ValueError, TypeError, RecursionError):
                backup = path.with_suffix(".corrupt")
                if not backup.exists():
                    with _workspace(path.parent) as work:
                        copy = Path(work) / "corrupt"
                        shutil.copyfile(path, copy)
                        with copy.open("rb") as stream:
                            os.fchmod(stream.fileno(), 0o600)
                            os.fsync(stream.fileno())
                        os.replace(copy, backup)
                raise VendorCmdError("雨林存档损坏，已保留原档和备份") from None
        if action in ("new", "import"):
            require_save_confirm(arguments, lambda: exists, game_name="jungle")
        elif not exists:
            raise VendorCmdError("先 new")
        if action == "export":
            return json.dumps(state, ensure_ascii=False)
        with _workspace(path.parent) as work:
            staged = Path(work) / SAVE_NAME
            if exists:
                shutil.copyfile(path, staged)
                if action in ("new", "import"):
                    # Verify even a confirmed restart cannot mask an unreadable old game.
                    _cli(work, "status", [])
                    staged.unlink()
            if action == "import":
                try:
                    data = parse_import_save_data(arguments.get("save_data"))
                except RecursionError:
                    raise VendorCmdError("雨林存档嵌套过深") from None
                _validate(data)
                if data.get("checkpoint") is not None:
                    staged.write_text(json.dumps(data["checkpoint"], ensure_ascii=False), encoding="utf-8")
                    _cli(work, "status", [])
                staged.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
                _cli(work, "status", [])
                output = "存档导入成功"
            else:
                previous_inode = staged.stat().st_ino if staged.exists() else None
                output = _cli(work, action, words)
                if action in READ_ONLY or (action == "hunt" and _hunt_query(words, state)):
                    game_activity.observe_change(False, False)
                    return output
                if not staged.is_file() or staged.stat().st_ino == previous_inode:
                    raise VendorCmdError("引擎未写入本次行动，原档已保留")
                after = _load(staged)
            with staged.open("rb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                os.fsync(stream.fileno())
            os.replace(staged, path)
            if action != "import":
                jungle_analytics.observe_commit(action, state["dead"] if exists else None, after, work)
            game_activity.observe_change(False, True)
            return output


def play(arguments):
    player = require_player_id(arguments.get("player_id"))
    action, words = _command(arguments)
    try:
        output = _transaction(arguments, _path(player), action, words)
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise VendorCmdError("雨林命令或存档读写失败，原档已保留") from exc
    return {"game": "jungle", "player_id": player, "text": output}


def save_summary(player_id):
    path = _path(player_id)
    if any(p.is_symlink() for p in (path.parent.parent, path.parent, path)) or not path.is_file():
        return None
    try:
        with save_directory_locks(path.parent):
            state = _load(path)
    except FileNotFoundError:
        return None
    except (VendorCmdError, ValueError, TypeError, RecursionError):
        return {"error": "雨林存档损坏，已保留原档"}
    return {"turn": state["turn"], "day": int(state["time"] // 24) + 1,
            "difficulty": state.get("difficulty", "welcome"), "dead": state["dead"]}

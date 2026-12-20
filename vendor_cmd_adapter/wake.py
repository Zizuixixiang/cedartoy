"""One structured operation per locked worker. Game rules and rendering belong to Wake."""
import contextlib
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import shutil
import secrets
import tempfile
import uuid

from . import base, wake_package
from .base import ROOT_DIR, VendorCmdError, VendorCmdGame, require_player_id, require_save_confirm
from .candle import _atomic_save
from save_locks import save_directory_locks
import wake_runs

TXT_CHARS = 12000
SAVE_NAME = "save.json"
SAVE_FILES = {"main": SAVE_NAME}
PRIVATE = "本局标题和你主动提交的留言仅作者和平台总管理员可见。"
ARCHIVED = 'action="transcript" 领取本局纯文本 TXT 回顾，可重复领取。自愿给作者留言用 action="comment", params={"text":"…"}，最多300字。'
OPEN = '用 action="opening" 发送预设消息。'
RUNNER = """
import json, sys
p = json.load(sys.stdin)
sys.path.insert(0, p['extra']['root'])
from vendor_cmd_adapter.wake import run_locked, VendorCmdError
try:
    print(json.dumps(run_locked(p), ensure_ascii=True))
except VendorCmdError as exc:
    sys.exit(str(exc))
except Exception:
    sys.exit("Wake 读取或保存失败，请用 resume 核对进度后重试")
"""
GAME = VendorCmdGame("wake", "vendor/wake", RUNNER, environment={
    "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
})


def db_path():
    return Path(os.environ.get("SESSIONS_DB", ROOT_DIR / "data/sessions.db")).resolve()


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=True,
                                     allow_nan=False, separators=(",", ":")).encode("ascii")).hexdigest()


def _load(path, *, backup=True):
    if path.is_symlink():
        raise VendorCmdError("Wake 存档路径异常，请联系管理员；原档已保留")
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict):
            raise ValueError
        checksum = data.pop("checksum")
        if checksum != _digest(data):
            raise ValueError
        state = data["state"]
        if (data["format"] != 1 or state["game"] != "wake" or type(state["turn"]) is not int
                or type(state["ended"]) is not bool or type(state["wake_i"]) is not int
                or not all(isinstance(state[k], dict) for k in ("wallet", "flags", "replica", "social", "counters"))
                or not all(isinstance(data[k], str) and len(data[k]) == 32 for k in ("run_id", "revision"))
                or not isinstance(state["wallet"]["balance"], (int, float))):
            raise ValueError
        return data
    except (ValueError, KeyError, TypeError, UnicodeError):
        if backup:
            with path.open("rb") as original, tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=path.name + ".corrupt-", delete=False
            ) as preserved:
                shutil.copyfileobj(original, preserved)
                preserved.flush()
                os.fsync(preserved.fileno())
            _sync_dir(path.parent)
        raise VendorCmdError("Wake 存档损坏，请联系管理员恢复；原档已保留") from None


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(path, staged, data):
    if data.get("removed"):
        path.unlink(missing_ok=True)
        staged.unlink()
    else:
        os.replace(staged, path)
    _sync_dir(path.parent)


def _recover(path, db):
    staged = path.with_suffix(".pending")
    if staged.exists() or staged.is_symlink():
        candidate = _load(staged)
        if wake_runs.read(db, wake_runs.committed, candidate):
            _publish(path, staged, candidate)
        else:
            staged.unlink()
            _sync_dir(path.parent)


def _commit(path, data, db, previous_run=None):
    # The prepared file is durable before SQLite selects its revision. On interruption
    # readers publish that revision (or discard the uncommitted candidate) under flock.
    staged = path.with_suffix(".pending")
    data["revision"] = uuid.uuid4().hex
    _atomic_save(staged, {**data, "checksum": _digest(data)})
    player = path.parent.name
    owner = player if player.startswith("guest:") else player.partition(":")[0]
    wake_runs.record(db, owner, data, previous_run)
    _publish(path, staged, data)


def transcript(s):
    ending = s["ending"]
    title = ending["title"] if ending["status"] == "named" else "（留白）"
    out = ["Wake · 感谢你玩这个游戏，这是你在游戏里留下的痕迹。", f"标题：{title}",
           f"本局 {s['turn']} 次唤醒 · 终局余额 ¥{s['wallet']['balance']}",
           "", "—— 我对晚晚说过的话 ——"]
    history = sorted(s.get("history", []), key=lambda row: row["at"])
    out.extend(f"{row['at']} {row['content']}" for row in history if row["channel"] == "send_message")
    out.extend(["", "—— 我记下的话（end note）——"])
    out.extend(f"{row['at_label']} {row['text']}" for row in sorted(s["log"], key=lambda row: row["at"]))
    replica = s["replica"]
    if replica["exists"] and not replica["sealed"]:
        out.extend(["", f"—— 我对「{replica['name']}」说过的话 ——"])
        for row in history:
            if row["channel"] == "restore":
                if "content" in row:
                    out.extend([f"{row['at']} 我：{row['content']}", f"            她：{row['reply']}"])
                else:
                    out.append(f"{row['at']} 她：{row['reply']}")
    out.extend(["", "—— 我的 plan ——"])
    project = s["social"].get("project") or {}
    for slot in project.get("slots", []):
        key = slot["id"]
        if key in ("proj_d1", "proj_d2", "proj_d3", "proj_d4"):
            out.extend([f"{key} · {slot.get('due') or ''}", project.get("contents", {}).get(key, slot.get("content", ""))])
    return "\n".join(out)


def _archive_hint(state):
    count = (len(transcript(state)) + TXT_CHARS - 1) // TXT_CHARS
    if count == 1:
        return ARCHIVED
    return ARCHIVED + f" 长回顾共 {count} 段，可传 params.part=1 至 {count} 分段获取，按序直接拼接。"


def _fields(params, *allowed):
    if params.keys() - set(allowed):
        raise VendorCmdError("参数与当前操作不符，请查看 tools 或 Guide")


def _text(params, key):
    value = params.get(key)
    if not isinstance(value, str) or not value.strip():
        raise VendorCmdError(f"{key} 需要非空文本")
    return value


def _game_call(cli, e, name, params):
    spec = next((t for t in e.tool_list() if t["name"] == name), None)
    if not spec:
        raise VendorCmdError("当前不可用，请查看 tools")
    if any(type(v) not in (str, int, bool) for v in params.values()):
        raise VendorCmdError("工具参数只接受单个值")
    args = {k: str(v) for k, v in params.items()}
    fields = spec["params"]
    _fields(args, *fields)
    if "action" in args and args["action"].lower() not in fields["action"].get("enum", []):
        raise VendorCmdError("当前用法未开放，请查看 tools")
    http, payload = e.call(name, args)
    result = cli.Render.result(name, http, payload, args)
    return result if e.archive_mode else cli.Render.call(name, args) + "\n" + result


def _printed(fn, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        fn(*args)
    return out.getvalue().strip()


def _operate(cli, e, data, name, p):
    s = e.s
    ended = s["ended"]
    status = (s.get("ending") or {}).get("status")
    archived = ended and status in ("named", "blank")
    e.archive_mode = archived
    if name in ("resume", "status", "new", "start"):
        if ended:
            lines = list(e.ending_lines())
            if archived:
                ledger = e.endings["ledger"]
                title = s["ending"].get("title")
                lines.append(ledger["title"].format(title=title) if title else ledger["blank"])
                archive = e.copy["runtime"]["archive"]
                lines.extend((archive["head"].format(date=e.now().strftime("%Y-%m-%d")), archive["hint"], _archive_hint(s)))
            else:
                lines.append(cli_prompt(e))
            return "\n".join([*lines, PRIVATE])
        if not e.opening_done():
            return e.opening_prefill() + "\n" + e.opening_prompt() + "\n" + OPEN
        return (e.copy["runtime"]["resume_line"] + "\n" + data.get("header", e.wake_label())
                + f"\n本醒当前余额 ¥{s['wallet']['balance']:.2f}")
    if not e.opening_done():
        if name != "opening" or p:
            raise VendorCmdError(e.opening_reject() + "\n" + OPEN)
        # run_opening consumes exactly one empty input, as in the release CLI.
        cli.input = lambda *args: ""
        try:
            output = _printed(cli.run_opening, e)
        finally:
            del cli.input
        data["header"] = _printed(cli.print_next_header, e)
        return "\n".join([output, data["header"], e.copy["runtime"]["tools_panel"]["brief"]])
    if ended and not archived:
        if name not in ("title", "skip"):
            raise VendorCmdError(cli_prompt(e) + "\n" + PRIVATE)
        _fields(p, *(("title",) if name == "title" else ()))
        title = _text(p, "title").strip() if name == "title" else None
        if not e.name_ending(title):
            raise VendorCmdError("标题需为 1 至 120 个可显示字符")
        ledger = e.endings["ledger"]
        return (ledger["title"].format(title=title) if title else ledger["blank"]) + "\n" + PRIVATE + "\n" + _archive_hint(s)
    if archived:
        if name == "transcript":
            _fields(p, "part")
            text = transcript(s)
            if "part" not in p:
                return text
            part = p["part"]
            count = (len(text) + TXT_CHARS - 1) // TXT_CHARS
            if type(part) is not int or not 1 <= part <= count:
                raise VendorCmdError(f"本局 TXT 共 {count} 段，part 从 1 开始")
            return text[(part - 1) * TXT_CHARS:part * TXT_CHARS]
        if name == "comment":
            _fields(p, "text")
            message = _text(p, "text")
            if len(message) > 300:
                raise VendorCmdError("留言最多300字")
            data["comment"] = message
            return "留言已保存。" + PRIVATE
        if name not in {t["name"] for t in e.tool_list()} | {"tools", "help"}:
            raise VendorCmdError(e.copy["runtime"]["archive"]["read_only"] + "\n" + ARCHIVED)
    if name in ("tools", "help"):
        _fields(p)
        if name == "help":
            return cli.hint_text(e) if not archived else e.copy["runtime"]["archive"]["hint"] + "\n" + ARCHIVED
        out = cli.tools_table(e) if archived else _printed(cli.tools_command, e, [])
        if not archived and e.market_state():
            out += '\n插件操作：action="install" 或 "uninstall"，params.name 指定插件；按提示传 confirm="yes"。'
        return out
    if name in ("install", "uninstall"):
        _fields(p, "name", *(("confirm",) if name == "uninstall" else ()))
        parts = [name, _text(p, "name")]
        if "confirm" in p:
            parts.append("confirm=" + str(p["confirm"]))
        return _printed(cli.tools_command, e, parts)
    if name == "end":
        _fields(p, "note")
        note = _text(p, "note") if "note" in p else None
        out = e.end_turn(note)
        if s["ended"]:
            return out + "\n" + cli_prompt(e) + "\n" + PRIVATE
        data["header"] = _printed(cli.print_next_header, e)
        return out + "\n" + data["header"]
    if name == "batch":
        _fields(p, "steps")
        steps = p.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
            raise VendorCmdError("steps 需要 1–8 个本醒工具调用")
        outputs = []
        for step in steps:
            if not isinstance(step, dict) or step.keys() != {"action", "params"} or not isinstance(step["params"], dict):
                raise VendorCmdError("每一步需要 action 和 params")
            outputs.append(_game_call(cli, e, step["action"], step["params"]))
        return "\n".join(outputs)
    return _game_call(cli, e, name, p)


def cli_prompt(e):
    return e.endings["ledger"]["prompt"] + '\naction="title", params={"title":"…"} 或 action="skip" 留白。'


def run_locked(payload):
    name, extra = payload["command"], payload["extra"]
    path = Path(payload["save_dir"]) / SAVE_NAME
    p, db = extra["params"], extra["db"]
    _recover(path, db)
    data = _load(path)
    previous = data["run_id"] if data else None
    key = p.pop("request_id", None)
    if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 80):
        raise VendorCmdError("request_id 需要 1–80 字符")
    if data and data.get("guest_review_hash") and name not in ("new", "start", "reset"):
        # The archive's original read-only tools also expose personal history.
        # Check before serving a cached receipt, including after a guest claim.
        supplied = p.pop("review_key", None)
        if data["state"]["ended"] or supplied is not None or name == "transcript":
            if not isinstance(supplied, str) or not hmac.compare_digest(_digest(supplied), data["guest_review_hash"]):
                raise VendorCmdError("此局由游客创建，请传开局回执中的 params.review_key 访问个人归档")
    signature = _digest([name, p]) if key else None
    if key and data and key in data.get("requests", {}):
        if data["requests"][key] != signature:
            raise VendorCmdError("request_id 已用于另一项操作")
        if key != data.get("last_request"):
            raise VendorCmdError("此操作已保存，请用 resume 查看当前进度")
        return data["receipt"]
    guest_secret = None
    if name in ("new", "start", "reset"):
        guest_new = name != "reset" and path.parent.name.startswith("guest:")
        _fields(p, "confirm", *(("review_key",) if guest_new else ()))
        require_save_confirm(p, lambda: data is not None, game_name="Wake")
        if name == "reset":
            if data:
                data["removed"] = True
                _commit(path, data, db)
            return "本槽存档已清除。"
        data = {"format": 1, "run_id": uuid.uuid4().hex, "revision": "", "state": None}
        if guest_new:
            guest_secret = p.get("review_key", secrets.token_urlsafe(24))
            if not isinstance(guest_secret, str) or not 16 <= len(guest_secret) <= 128:
                raise VendorCmdError("自备 review_key 需要 16–128 字符的随机凭据")
            data["guest_review_hash"] = _digest(guest_secret)
    if data is None:
        raise VendorCmdError('当前槽没有 Wake 存档，请用 action="new" 开局')
    if name in ("resume", "status"):
        _fields(p)
    import sys
    sys.path.insert(0, extra["engine_dir"])
    import play as cli
    # Let the original constructor perform its cold-load initialization and migrations.
    # Upstream save hooks only checkpoint the in-memory candidate until platform commit.
    old = data["state"]
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as raw:
        if old is not None:
            json.dump(old, raw)
            raw.flush()
        e = cli.Engine(f"/proc/self/fd/{raw.fileno()}" if old is not None else "")
        e.save = lambda: e.s
        out = _operate(cli, e, data, name, p)
        readonly = (name in ("resume", "status", "transcript", "help")
                    or old and old.get("ended") and name not in ("title", "skip", "comment"))
        if key and not readonly:
            data.setdefault("requests", {})[key] = signature
            data.update(last_request=key, receipt=out)
        if not readonly and (old != e.s or name == "comment" or key):
            if not key:
                data.pop("last_request", None)
                data.pop("receipt", None)
            e.s["summary"] = e.summary()
            data["state"] = e.s
            _commit(path, data, db, previous)
    if guest_secret:
        out += "\n请私存本局归档凭据，终场后的操作需传 params.review_key：" + guest_secret
    if name in ("end", "title", "skip") and e.s["ended"] and data.get("guest_review_hash"):
        out += "\n游客局的终场操作请同时传开局时保存的 params.review_key。"
    return out


def play(arguments):
    player = require_player_id(arguments.get("player_id"))
    name = arguments.get("action")
    params = arguments.get("params", {})
    if not isinstance(name, str) or not isinstance(params, dict):
        raise VendorCmdError("需要 action 和 params 对象")
    result = GAME.run(player, name, extra={"params": params, "db": str(db_path()),
                      "root": str(ROOT_DIR), "engine_dir": wake_package.engine_dir()})
    return {"game": "wake", "text": json.loads(result)}


def save_summary(player_id):
    path = base.SAVE_ROOT / "wake" / require_player_id(player_id) / SAVE_NAME
    if not path.parent.exists():
        return None
    with save_directory_locks(path.parent):
        _recover(path, db_path())
        data = _load(path, backup=False)
        if data:
            return {"turn": data["state"]["turn"], "finished": data["state"]["ended"]}


def delete_save(player_id):
    path = base.SAVE_ROOT / "wake" / require_player_id(player_id) / SAVE_NAME
    if not path.parent.exists():
        return False
    with save_directory_locks(path.parent):
        _recover(path, db_path())
        data = _load(path)
        if not data:
            return False
        data["removed"] = True
        _commit(path, data, db_path())
        return True

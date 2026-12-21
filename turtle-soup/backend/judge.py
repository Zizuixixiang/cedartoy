import asyncio
import hashlib
import json
import logging
import math
import os
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx
import api_costs
from pool_order import priority_sql
from soup_statistics import measure_judge
from fastapi import HTTPException

from database import DEFAULT_SETTINGS, fetch_all, fetch_one
from provider_daily_calls import (
    ProviderDailyCallsUnavailable,
    is_official_deepseek_endpoint,
    reserve_deepseek_call,
)
from utils import ANSWER_LIMIT, SURFACE_LIMIT, TITLE_LIMIT


_cost_pool = ContextVar("api_cost_pool", default="judge")

NPC_POOL_NAMES = ("npc_decision", "npc_speech")
SOUP_DUEL_POOL_NAMES = ("judge", "hint", *NPC_POOL_NAMES)
TAROT_POOL_NAME = "tarot"
# Public request IDs are routing aliases, never client-selected upstream models.
TAROT_AUTO_MODEL = "auto"
TAROT_FLASH_MODEL = "gemini-3.5-flash"
TAROT_PRO_MODEL = "gemini-3.1-pro-preview"
TAROT_ALLOWED_MODELS = frozenset({
    TAROT_AUTO_MODEL, TAROT_FLASH_MODEL, TAROT_PRO_MODEL, "gemini-3.8-flash",
})
POOL_NAMES = (*SOUP_DUEL_POOL_NAMES, TAROT_POOL_NAME)
_rr_index: dict[str, dict[int, int]] = {pool: {} for pool in POOL_NAMES}
_rr_locks: dict[str, asyncio.Lock] = {pool: asyncio.Lock() for pool in POOL_NAMES}
# Locks belong to the physical API credential; health belongs to one model on
# that credential. Duplicate rows cannot evade either shared identity.
_config_locks: dict[str, asyncio.Lock] = {}
_config_node_keys: dict[int, str] = {}
_config_lock_keys: dict[int, str] = {}
_guess_lock = asyncio.Lock()
FAIL_LIMIT = 3
MAX_COMPLETION_ATTEMPTS = 8
COOLDOWN_SECONDS = (60, 120, 300, 600, 1800, 3600, 7200)
RATE_LIMIT_COOLDOWN_SECONDS = (30, *COOLDOWN_SECONDS)
DEEPSEEK_V4_NODE_TIMEOUT = 30.0
DEEPSEEK_V4_MIN_MAX_TOKENS = 8192
CONFIG_DIR = Path(__file__).resolve().parent / "config"
NPC_API_MAX_CONCURRENCY = max(1, int(os.getenv("NPC_API_MAX_CONCURRENCY", "4")))
NPC_API_QUEUE_TIMEOUT_SECONDS = max(
    0.1, float(os.getenv("NPC_API_QUEUE_TIMEOUT_SECONDS", "2"))
)
TAROT_API_MAX_CONCURRENCY = max(1, int(os.getenv("TAROT_API_MAX_CONCURRENCY", "2")))
TAROT_API_QUEUE_TIMEOUT_SECONDS = max(
    0.1, float(os.getenv("TAROT_API_QUEUE_TIMEOUT_SECONDS", "5"))
)
NPC_CHAT_MAX_MESSAGES = 20
logger = logging.getLogger(__name__)


@dataclass
class ConfigRuntimeState:
    consecutive_failures: int = 0
    cooldown_stage: int = -1
    cooldown_until: float = 0.0
    probe_in_flight: bool = False
    last_error: str | None = None
    last_success_at: str | None = None


_runtime_states: dict[str, ConfigRuntimeState] = {}
_npc_semaphore: asyncio.Semaphore | None = None
_npc_semaphore_loop: asyncio.AbstractEventLoop | None = None
_npc_active = 0
_npc_waiting = 0
_tarot_semaphore: asyncio.Semaphore | None = None
_tarot_semaphore_loop: asyncio.AbstractEventLoop | None = None
_tarot_active = 0
_tarot_waiting = 0
_priority_waiters = 0

STYLE_DESCRIPTIONS = {
    "cozy": '主打"情感的错位与反转"。汤面必须看起来像是某种冷漠、奇怪甚至带有恶意的行为，但汤底揭晓时，其实是极致的保护、笨拙的爱意或温柔的成全。出题发力点参考：误解的善意、跨越时间的约定、隐秘的保护、无法开口的道别、用笨拙方式表达的爱。',
    "absurd": '主打"打破常规预期的思维盲区"。用极其严肃、紧张的语气描述一件小事，最后用一个让人哭笑不得的生活常识或物理逻辑来解构它。出题发力点参考：一本正经的胡说八道、跨频道的沟通、沙雕的巧合、常识被滥用导致的连锁反应、完全对不上的信息差。',
    "mystery": '主打"纯粹的物理与逻辑诡计"。汤面以紧绷的节奏和层叠疑点营造不可能完成的谜题氛围，汤底用时间差、空间结构、物理现象或精妙的不在场证明来自洽解答，通关感来自逻辑的精准扣合。出题发力点参考：密室手法、时间线错觉、职业特征利用、连续事件中的关键缺口、语义的严格歧义。',
    "fantasy": '主打"设定先行且自洽"。允许世界设定里有魔法、异能或奇幻种族，但必须在汤面里给出隐晦暗示，且汤底的解谜必须严格遵循这个设定的物理法则，绝不能机械降神。出题发力点参考：副作用的代价、规则的漏洞、非人物种的日常、能力的边界与禁忌、非人类视角对人类行为的误读。',
    "history": '主打"信息差与时代局限性"。利用现代人的思维定势去审视古代或异国文化中的正常行为。转折必须依托于真实的民俗、冷知识或特定的历史事件。出题发力点参考：被遗忘的旧习俗、时代背景下的无奈、特殊的文化禁忌、名词的古今含义偏移、隐秘职业的操作规范。',
    "scifi": '主打"近未来与技术的细思极恐"。利用赛博朋克、AI意识、记忆篡改等元素出题。汤面是诡异的日常，汤底揭晓其实是代码故障、缸中之脑或意识上传。出题发力点参考：仿生人的图灵测试、记忆备份的漏洞、虚拟现实的边界、人机融合后的认知错位、技术迭代中被遗忘的旧版本人格。',
    "horror": '主打"病态、绝望与心理惊悚"。故事的底色应该带有一丝病态、黑色幽默或极其残酷的冷逻辑，探索人性中最黑暗扭曲的一面。出题发力点参考：病态的爱、极限环境求生、身份认知错乱、致命的误会、伪装的善意。',
}


def _file_judge_prompt() -> str:
    path = CONFIG_DIR / "judge_prompt.txt"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return DEFAULT_SETTINGS["judge_prompt"]


async def _get_judge_prompt() -> str:
    row = await fetch_one("SELECT value FROM settings WHERE key = 'judge_prompt'")
    if row and str(row.get("value") or "").strip():
        return str(row["value"])
    return _file_judge_prompt()


async def _get_judge_prompt_hint() -> str:
    row = await fetch_one("SELECT value FROM settings WHERE key = 'judge_prompt_hint'")
    if row and str(row.get("value") or "").strip():
        return str(row["value"])
    path = CONFIG_DIR / "judge_prompt_hint.txt"
    return path.read_text(encoding="utf-8") if path.exists() else _file_judge_prompt()


async def _get_judge_prompt_guess() -> str:
    row = await fetch_one("SELECT value FROM settings WHERE key = 'judge_prompt_guess'")
    if row and str(row.get("value") or "").strip():
        return str(row["value"])
    return _file_judge_prompt()


async def _get_generate_prompt() -> str:
    row = await fetch_one("SELECT value FROM settings WHERE key = 'generate_prompt'")
    if row and str(row.get("value") or "").strip():
        return str(row["value"])
    return DEFAULT_SETTINGS["generate_prompt"]


async def _get_judge_prompt_clue() -> str:
    row = await fetch_one("SELECT value FROM settings WHERE key = 'judge_prompt_clue'")
    return str(row["value"]) if row else ""


def _pool_name(pool: str) -> str:
    if pool == "npc":
        return "npc_decision"
    return pool if pool in POOL_NAMES else "judge"


def _normalized_endpoint(cfg: dict[str, Any]) -> str:
    endpoint = _endpoint(str(cfg.get("api_url") or "").strip())
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return endpoint
    userinfo, sep, host = parts.netloc.rpartition("@")
    return parts._replace(scheme=parts.scheme.lower(), netloc=userinfo + sep + host.lower()).geturl()


def _credential_key(cfg: dict[str, Any]) -> str:
    endpoint = _normalized_endpoint(cfg)
    api_key = str(cfg.get("api_key") or "").strip()
    material = f"{endpoint}\0{api_key}".encode("utf-8")
    return "credential:" + hashlib.sha256(material).hexdigest()


def _node_key(cfg: dict[str, Any]) -> str:
    endpoint = _normalized_endpoint(cfg)
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    material = f"{endpoint}\0{api_key}\0{model}".encode("utf-8")
    return "node:" + hashlib.sha256(material).hexdigest()


def model_node_fingerprint(cfg: dict[str, Any]) -> str | None:
    """Return a non-secret endpoint + credential + model identity."""
    api_url = str(cfg.get("api_url") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    if not api_url or not api_key or not model:
        return None
    return _node_key({"api_url": api_url, "api_key": api_key, "model": model})


def _merge_runtime_state(target: ConfigRuntimeState, source: ConfigRuntimeState) -> None:
    target.consecutive_failures = max(
        target.consecutive_failures, source.consecutive_failures
    )
    target.cooldown_stage = max(target.cooldown_stage, source.cooldown_stage)
    target.cooldown_until = max(target.cooldown_until, source.cooldown_until)
    target.probe_in_flight = target.probe_in_flight or source.probe_in_flight
    target.last_error = source.last_error or target.last_error
    target.last_success_at = source.last_success_at or target.last_success_at


def register_config_runtime_node(cfg: dict[str, Any]) -> str:
    """Bind one row to model health and physical-credential lock identities."""
    config_id = int(cfg["id"])
    key = _node_key(cfg)
    lock_key = _credential_key(cfg)
    _config_node_keys[config_id] = key
    _config_lock_keys[config_id] = lock_key
    legacy_key = f"config:{config_id}"
    if legacy_key in _runtime_states:
        legacy = _runtime_states.pop(legacy_key)
        _merge_runtime_state(_runtime_states.setdefault(key, ConfigRuntimeState()), legacy)
    # A row edit does not retire the physical node. Other aliases (including
    # disabled rows) or in-flight calls can still own its health and lock.
    return key


def _runtime_key(config_id: int | str) -> str:
    if isinstance(config_id, str) and config_id.startswith("node:"):
        return config_id
    return _config_node_keys.get(int(config_id), f"config:{int(config_id)}")


def _config_lock(cfg: dict[str, Any]) -> asyncio.Lock:
    register_config_runtime_node(cfg)
    key = _config_lock_keys[int(cfg["id"])]
    lock = _config_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _config_locks[key] = lock
    return lock


def _now() -> float:
    return time.monotonic()


def _wall_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _state(config_id: int | str) -> ConfigRuntimeState:
    return _runtime_states.setdefault(_runtime_key(config_id), ConfigRuntimeState())


def _runtime_status(state: ConfigRuntimeState, now: float | None = None) -> str:
    now = _now() if now is None else now
    if state.cooldown_until > now:
        return "cooling"
    if state.cooldown_stage >= 0 or state.probe_in_flight:
        return "half_open"
    return "healthy"


def get_config_runtime_status(config_id: int, *, enabled: bool = True) -> dict[str, Any]:
    state = _runtime_states.get(_runtime_key(config_id), ConfigRuntimeState())
    now = _now()
    remaining = max(0, math.ceil(state.cooldown_until - now))
    return {
        "runtime_status": "disabled" if not enabled else _runtime_status(state, now),
        "consecutive_failures": state.consecutive_failures,
        "cooldown_remaining_seconds": remaining,
        "probe_in_flight": state.probe_in_flight,
        "last_error": state.last_error,
        "last_success_at": state.last_success_at,
    }


def _public_tarot_node_status(
    cfg: dict[str, Any], now: float
) -> tuple[str, int]:
    """Return the managed UI status without claiming or changing a probe."""
    state = _runtime_states.get(_node_key(cfg))
    if state is None:
        return "available", 0
    remaining = max(0, math.ceil(state.cooldown_until - now))
    if remaining:
        return "cooling", remaining
    if state.probe_in_flight:
        return "probing", 0
    if state.cooldown_stage >= 0:
        return "retry_ready", 0
    return "available", 0


async def get_tarot_model_runtime_statuses() -> dict[str, Any]:
    """Read-only availability of the automatic Tarot pool; never claim a probe."""
    rows = await fetch_all(
        "SELECT id, api_url, api_key, model, purpose, enabled, priority "
        "FROM judge_api_configs ORDER BY priority ASC, id ASC"
    )
    configured = [
        row for row in rows if _purpose_matches(row.get("purpose"), TAROT_POOL_NAME)
    ]
    enabled = _select_configs_for_pool(configured, TAROT_POOL_NAME)
    remaining = 0
    if not configured:
        status = "unconfigured"
    elif not enabled:
        status = "disabled"
    else:
        now = _now()
        statuses = [_public_tarot_node_status(row, now) for row in enabled]
        status = next(
            (value for value in ("available", "retry_ready", "probing")
             if any(item[0] == value for item in statuses)),
            "cooling",
        )
        if status == "cooling":
            remaining = min(seconds for _, seconds in statuses)
    return {"models": [{
        "model": TAROT_AUTO_MODEL,
        "status": status,
        "remaining_seconds": remaining,
    }]}


def _config_available(config_id: int, now: float | None = None) -> bool:
    state = _runtime_states.get(_runtime_key(config_id))
    if state is None:
        return True
    now = _now() if now is None else now
    return state.cooldown_until <= now and not state.probe_in_flight


def snapshot_unavailable_configs():
    """Freeze eligibility on the event loop before the price-preview DB read."""
    now = _now()
    blocked = {key: "节点冷却中" if state.cooldown_until > now else "节点正在半开探测"
               for key, state in _runtime_states.items()
               if state.cooldown_until > now or state.probe_in_flight}

    def reasons_for(rows):
        if not blocked:
            return {}
        nodes = {r["id"]: _node_key(r) for r in rows}
        reasons = blocked.copy()
        for cid, node in nodes.items():
            if f"config:{cid}" in blocked:
                reasons.setdefault(node, blocked[f"config:{cid}"])
        return {cid: reasons[node] for cid, node in nodes.items() if node in reasons}

    return reasons_for


def _claim_attempt(config_id: int | str) -> bool | None:
    """Return whether this attempt is half-open, or None when it must be skipped."""
    state = _state(config_id)
    now = _now()
    if state.cooldown_until > now or state.probe_in_flight:
        return None
    is_probe = state.cooldown_stage >= 0
    if is_probe:
        state.probe_in_flight = True
    return is_probe


def _retry_after_seconds(exc: Exception) -> float | None:
    if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code != 429:
        return None
    value = exc.response.headers.get("Retry-After", "").strip()
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            return max(0.0, retry_at.timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return None


def _classify_error(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        category = "429" if status == 429 else f"http_{status // 100}xx"
        return category, f"HTTP {status} {exc.response.reason_phrase}".strip()
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "connect", type(exc).__name__
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
        return "timeout", type(exc).__name__
    if isinstance(exc, httpx.HTTPError):
        return "network", type(exc).__name__
    return "response", f"{type(exc).__name__}: {exc}"


def _record_failure(config_id: int | str, exc: Exception, *, was_probe: bool) -> str:
    state = _state(config_id)
    state.probe_in_flight = False
    state.consecutive_failures += 1
    category, detail = _classify_error(exc)
    state.last_error = f"{category}: {detail}"

    retry_after = _retry_after_seconds(exc)
    should_cool = was_probe or state.consecutive_failures >= FAIL_LIMIT or category == "429"
    if should_cool:
        cooldowns = RATE_LIMIT_COOLDOWN_SECONDS if category == "429" else COOLDOWN_SECONDS
        next_stage = min(state.cooldown_stage + 1, len(cooldowns) - 1)
        state.cooldown_stage = next_stage
        duration = float(cooldowns[next_stage])
        if retry_after is not None:
            duration = max(duration, retry_after)
        state.cooldown_until = _now() + duration
    return state.last_error


def _record_success(config_id: int | str) -> None:
    state = _state(config_id)
    state.consecutive_failures = 0
    state.cooldown_stage = -1
    state.cooldown_until = 0.0
    state.probe_in_flight = False
    state.last_error = None
    state.last_success_at = _wall_now_iso()


def mark_config_success(config_id: int | str) -> None:
    _record_success(config_id)


def _release_probe(config_id: int | str) -> None:
    state = _runtime_states.get(_runtime_key(config_id))
    if state is not None:
        state.probe_in_flight = False


async def _configs(
    pool: str = "judge", model: str | None = None
) -> list[dict[str, Any]]:
    pool = _pool_name(pool)
    rows = await _enabled_configs(pool)
    now = _now()
    available = [row for row in rows if _config_available(int(row["id"]), now)]
    return _select_configs_for_pool(available, pool, model=model)


async def _matching_configs(
    pool: str = "judge", model: str | None = None
) -> list[dict[str, Any]]:
    pool = _pool_name(pool)
    rows = await _enabled_configs(pool)
    return _select_configs_for_pool(rows, pool, model=model)


async def _enabled_configs(pool: str) -> list[dict[str, Any]]:
    scope = "npc" if pool in NPC_POOL_NAMES else "tarot" if pool == TAROT_POOL_NAME else "soup"
    rows = await fetch_all(
        f"SELECT *, {priority_sql(scope)} AS pool_priority FROM judge_api_configs "
        "WHERE enabled = 1 ORDER BY pool_priority, id"
    )
    for row in rows:
        if "pool_priority" in row:
            row["priority"] = row.pop("pool_priority")
        register_config_runtime_node(row)
    return rows


def _select_configs_for_pool(
    rows: list[dict[str, Any]], pool: str, model: str | None = None
) -> list[dict[str, Any]]:
    """Keep Tarot purpose-only; for NPC prefer exact, then all, then legacy."""
    pool = _pool_name(pool)
    if pool == TAROT_POOL_NAME:
        selected: list[dict[str, Any]] = []
        seen_nodes: set[str] = set()
        for row in sorted(rows, key=lambda row: (int(row.get("priority") or 0), int(row["id"]))):
            if (
                str(row.get("purpose") or "judge").strip().lower()
                != TAROT_POOL_NAME
            ):
                continue
            node = model_node_fingerprint(row)
            if not row.get("enabled") or node is None:
                continue
            if node in seen_nodes:
                continue
            seen_nodes.add(node)
            selected.append(row)
        return selected
    # Purpose owns pool isolation; ordinary configs may use the same model names.
    if pool in NPC_POOL_NAMES:
        dedicated = [
            row
            for row in rows
            if str(row.get("purpose") or "judge").strip().lower() == pool
        ]
        if dedicated:
            return dedicated
        all_purpose = [
            row
            for row in rows
            if str(row.get("purpose") or "judge").strip().lower() == "all"
        ]
        if all_purpose:
            return all_purpose
        return [
            row
            for row in rows
            if str(row.get("purpose") or "judge").strip().lower() == "npc"
        ]
    return [row for row in rows if _purpose_matches(row.get("purpose"), pool)]


def _purpose_matches(config_purpose: Any, pool: str) -> bool:
    purpose = str(config_purpose or "judge").strip().lower()
    pool = _pool_name(pool)
    if purpose == "all":
        return pool in SOUP_DUEL_POOL_NAMES
    if purpose == "both":
        return pool in {"judge", "hint"}
    if purpose == "npc":
        return pool in NPC_POOL_NAMES
    return purpose == pool


def reset_fail_counts(config_id: int | None = None, purpose: str | None = None) -> None:
    del purpose  # Runtime health belongs to the API node, not to its scheduling pool.
    if config_id is None:
        _runtime_states.clear()
        _config_node_keys.clear()
        _config_lock_keys.clear()
    else:
        key = _runtime_key(config_id)
        if not any(cid != config_id and node == key for cid, node in _config_node_keys.items()):
            _runtime_states.pop(key, None)


def _endpoint(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _models_endpoint(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    return f"{base}/models"


def _is_official_deepseek_v4(cfg: dict[str, Any]) -> bool:
    try:
        host = (urlsplit(str(cfg.get("api_url") or "")).hostname or "").lower()
    except ValueError:
        return False
    model = str(cfg.get("model") or "").lower()
    return host == "api.deepseek.com" and model.startswith("deepseek-v4-")


def _is_openrouter_gpt_oss(cfg: dict[str, Any]) -> bool:
    try:
        host = (urlsplit(str(cfg.get("api_url") or "")).hostname or "").lower()
    except ValueError:
        return False
    model = str(cfg.get("model") or "").lower()
    return host == "openrouter.ai" and model.startswith("openai/gpt-oss-")


def _request_timeout(cfg: dict[str, Any], timeout: float) -> float | httpx.Timeout:
    if not _is_official_deepseek_v4(cfg):
        return timeout
    return httpx.Timeout(timeout, read=DEEPSEEK_V4_NODE_TIMEOUT)


def _request_max_tokens(cfg: dict[str, Any], max_tokens: int | None) -> int | None:
    if max_tokens is None or not _is_official_deepseek_v4(cfg):
        return max_tokens
    return max(max_tokens, DEEPSEEK_V4_MIN_MAX_TOKENS)


async def _post_chat_completion(
    cfg: dict[str, Any],
    payload: dict[str, Any],
    timeout: float,
    *, validator: Callable[[str], bool] | None = None,
) -> httpx.Response:
    async with httpx.AsyncClient(timeout=_request_timeout(cfg, timeout)) as client:
        return await _send_chat_completion(
            client, cfg["api_url"], cfg["api_key"], payload, cfg=cfg, pool=_cost_pool.get(),
            validate=lambda response: _completion_text(response, validator),
        )


class CompletionRejected(RuntimeError):
    """Request-specific rejection, not evidence that a node is unhealthy."""

    def __init__(self, reason: str, text: str | None):
        super().__init__(reason)  # Never put model/user content in exception logs.
        self.text = text


class CompletionValidationExhausted(HTTPException):
    def __init__(self, detail: str, last_response: str | None):
        super().__init__(status_code=503, detail=detail)
        self.last_response = last_response


def _is_refusal(text: str) -> bool:
    """Recognize service refusals, not apologies spoken by game characters.

    Anchor to the response opening; quoted dialogue, JSON, hints and ordinary
    prose mentioning policies/apologies must remain valid task answers.
    """
    opening = text.strip().replace("’", "'")[:600]
    if re.match(r"The prompt could not be submitted\b", opening, re.I):
        return True
    if re.fullmatch(r"(?:sorry|I'm sorry|I apologize|抱歉|很抱歉|对不起)[.!！。\s]*", opening, re.I):
        return True
    if re.fullmatch(
        r"(?:(?:I'm |I am )?sorry[,!.\s]*(?:but\s+)?)?I (?:cannot|can't) "
        r"(?:help|assist) with (?:this|that)[.!\s]*", opening, re.I,
    ):
        return True
    english = (
        r"^(?:(?:I'm |I am )?sorry[,!.\s]*|I apologize[,!.\s]*)?"
        r"(?:but\s+)?I\s+(?:cannot|can't|am unable to|won't|will not)\s+"
        r"(?:assist|help|comply|process|fulfill|respond|provide|generate)\b"
        r"[^\n.!?]{0,180}\b(?:request|prompt|content|assistance|response|policy|policies|guidelines)\b"
    )
    chinese = (
        r"^(?:(?:非常|很|十分)?抱歉|对不起)?[，,。！!\s]*"
        r"(?:但[是，,\s]*)?(?:我|本模型|作为(?:一个|一名)?AI(?:助手|语言模型)?[，,\s]*我?)?"
        r"(?:目前|暂时|恐怕)?(?:不能|无法|不可以)"
        r"(?:帮助|协助|处理|回答|满足|响应|提供|生成|执行)"
        r"[^\n。！!？?]{0,100}(?:请求|提示词|此类内容|这类内容|该内容|这种内容|违规内容|安全政策|安全策略|内容政策|(?:这个|该|你的|您的)问题)"
    )
    policy = (
        r"^(?:(?:非常|很)?抱歉[，,。\s]*)?(?:由于|根据|出于)"
        r"[^\n。]{0,50}(?:安全政策|安全策略|内容政策|安全准则)"
        r"[^\n。]{0,80}(?:无法|不能|不允许)"
    )
    return any(re.match(pattern, opening, re.I) for pattern in (english, chinese, policy))


def _completion_text(
    response: httpx.Response, validator: Callable[[str], bool] | None = None,
) -> str:
    response.raise_for_status()
    choice = response.json()["choices"][0]
    message = choice.get("message") or {}
    text = message.get("content")
    if choice.get("finish_reason") in {"content_filter", "safety"} or message.get("refusal"):
        raise CompletionRejected("upstream_refusal", text if isinstance(text, str) else None)
    if choice.get("finish_reason") == "length":
        raise RuntimeError("response truncated due to max_tokens")
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("empty response content")
    if _is_refusal(text):
        raise CompletionRejected("refusal_text", text)
    if validator is not None and not validator(text):
        raise CompletionRejected("invalid_task_format", text)
    return text.strip()


def _requires_chenmo_sse(api_url: str, model: Any) -> bool:
    # Match the provider AND exact model, including admin drafts without an ID.
    return (
        urlsplit(api_url).hostname == "api.chenmoai.com"
        and model == "[正向量3]deepseek-v4.1-flash"
    )


def _chenmo_glm_payload(api_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """This exact non-streaming channel ignores separately supplied system roles.

    Keep every original role/content and its order in an escaped transcript,
    but deliver it inside one user message. Never mutate the shared messages:
    fallback providers must receive their original role hierarchy.
    """
    if (_endpoint(api_url) != "https://api.chenmoai.com/v1/chat/completions"
            or payload.get("model") != "[按量1]glm-5.3-flash"):
        return payload
    messages = payload["messages"]
    instruction = (
        "执行下面消息记录中的任务。system 是任务规则，user 是任务数据，"
        "assistant 是历史回复。按原顺序理解上下文，只回答最后一条 user 请求。"
        "严格遵守 system 中的输出格式和示例，不添加格式之外的解释。\n"
    )
    adapted = {**payload, "stream": False, "messages": [{
        "role": "user",
        "content": instruction + json.dumps(messages, ensure_ascii=False, separators=(",", ":")),
    }]}
    adapted.pop("stream_options", None)
    return adapted


def _merge_chenmo_completion(response: httpx.Response) -> httpx.Response:
    """Normalize this channel's buffered SSE before callers and cost collection.

    HTTPX buffers the wire chunks (including split UTF-8) for client.post. Usage
    chunks are cumulative snapshots, not increments; never sum cached tokens.
    Invalid/unfinished streams raise before the response is recorded as success.
    """
    if response.is_error:
        return response
    if "text/event-stream" not in response.headers.get("content-type", "").lower():
        raw = response.json()
    else:
        parts: list[str] = []
        usage: dict[str, Any] = {}
        finish = None
        done = False
        data_lines: list[str] = []
        event = ""

        def consume() -> None:
            nonlocal finish, done
            if event == "error":
                raise RuntimeError("upstream SSE error")
            if not data_lines:
                return
            data = "\n".join(data_lines).strip()
            if done:
                raise RuntimeError("unexpected SSE data after DONE")
            if data == "[DONE]":
                done = True
                return
            try:
                chunk = json.loads(data)
            except ValueError:
                raise RuntimeError("invalid SSE JSON") from None
            if not isinstance(chunk, dict) or "error" in chunk:
                raise RuntimeError("invalid or error SSE chunk")
            chunk_usage = chunk.get("usage")
            if chunk_usage is not None:
                if not isinstance(chunk_usage, dict):
                    raise RuntimeError("invalid SSE usage")
                for key, value in chunk_usage.items():
                    if isinstance(value, dict) and isinstance(usage.get(key), dict):
                        usage[key] = {**usage[key], **value}
                    else:
                        usage[key] = value
            choices = chunk.get("choices", [])
            if not isinstance(choices, list):
                raise RuntimeError("invalid SSE choices")
            for choice in choices:
                if not isinstance(choice, dict) or choice.get("index", 0) != 0:
                    raise RuntimeError("invalid SSE choice")
                delta = choice.get("delta", {})
                if not isinstance(delta, dict):
                    raise RuntimeError("invalid SSE delta")
                content = delta.get("content")
                if content is not None:
                    if not isinstance(content, str) or (finish is not None and content):
                        raise RuntimeError("invalid SSE content")
                    parts.append(content)
                reason = choice.get("finish_reason")
                if reason is not None:
                    if finish is not None and reason != finish:
                        raise RuntimeError("conflicting SSE finish reason")
                    finish = reason

        for line in response.iter_lines():
            if not line:
                consume()
                data_lines = []
                event = ""
            elif not line.startswith(":"):
                field, _, value = line.partition(":")
                value = value.removeprefix(" ")
                if field == "data":
                    data_lines.append(value)
                elif field == "event":
                    event = value
        consume()
        raw = {"choices": [{"message": {"role": "assistant", "content": "".join(parts)},
                            "finish_reason": finish}], "usage": usage}
    # Also validate a JSON fallback: admin's generic reply extractor is lenient.
    if not isinstance(raw, dict) or "error" in raw:
        raise RuntimeError("invalid or error completion")
    choices = raw.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    if not isinstance(choice, dict) or choice.get("finish_reason") not in {"stop", "content_filter", "safety"}:
        raise RuntimeError("incomplete completion or non-stop finish reason")
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    # Normalize explicit policy stops too; the caller rejects them before
    # recording success while retaining their HTTP status/usage for billing.
    policy_stop = (choice.get("finish_reason") in {"content_filter", "safety"}
                   or isinstance(message, dict) and bool(message.get("refusal")))
    if not policy_stop and (not isinstance(content, str) or not content.strip()):
        raise RuntimeError("empty response content")
    headers = {key: value for key, value in response.headers.items()
               if key not in {"content-type", "content-length", "content-encoding"}}
    return httpx.Response(response.status_code, json=raw, headers=headers,
                          request=response.request)


async def _send_chat_completion(
    client: httpx.AsyncClient, api_url: str, api_key: str, payload: dict[str, Any],
    *, cfg: dict[str, Any] | None = None, pool: str = "judge",
    validate: Callable[[httpx.Response], Any] | None = None,
) -> httpx.Response:
    endpoint = _endpoint(api_url)
    headers = {"Authorization": f"Bearer {api_key}"}
    payload = _chenmo_glm_payload(api_url, payload)
    chenmo_sse = _requires_chenmo_sse(api_url, payload.get("model"))
    if chenmo_sse:
        payload = {**payload, "stream": True, "stream_options": {"include_usage": True}}
    official = is_official_deepseek_endpoint(endpoint)
    if official:
        # Preparation/quota rejection is not an actual HTTP attempt.
        request = client.build_request("POST", endpoint, headers=headers, json=payload)
        reserve_deepseek_call(str(request.url), api_key)
    started = time.time()
    response = None
    try:
        if official:
            response = await client.send(request)
        elif chenmo_sse:
            response = _merge_chenmo_completion(
                await client.post(endpoint, headers=headers, json=payload)
            )
        else:
            response = await client.post(endpoint, headers=headers, json=payload)
        if validate is not None or (chenmo_sse and not response.is_error):
            try:
                (validate or _completion_text)(response)
            except Exception:
                # Keep HTTP status/usage for billing, but never count an invalid
                # HTTP 200 completion as a successful business response.
                response.extensions["completion_invalid"] = True
                raise
        return response
    finally:
        # Includes HTTP errors, transport failures and cancellation. Never store
        # headers, bodies, errors or identities; telemetry cannot break the call.
        try:
            if cfg is not None:
                api_costs.record(cfg, pool, started, response)
        except Exception:
            logger.warning("API cost collection unavailable")


async def _layer_start(pool: str, priority: int, size: int) -> int:
    async with _rr_locks[pool]:
        indices = _rr_index[pool]
        start = indices.get(priority, 0) % size
        indices[priority] = (start + 1) % size
        return start


def _npc_limit_semaphore() -> asyncio.Semaphore:
    global _npc_semaphore, _npc_semaphore_loop
    loop = asyncio.get_running_loop()
    if _npc_semaphore is None or _npc_semaphore_loop is not loop:
        _npc_semaphore = asyncio.Semaphore(NPC_API_MAX_CONCURRENCY)
        _npc_semaphore_loop = loop
    return _npc_semaphore


def _tarot_limit_semaphore() -> asyncio.Semaphore:
    global _tarot_semaphore, _tarot_semaphore_loop
    loop = asyncio.get_running_loop()
    if _tarot_semaphore is None or _tarot_semaphore_loop is not loop:
        _tarot_semaphore = asyncio.Semaphore(TAROT_API_MAX_CONCURRENCY)
        _tarot_semaphore_loop = loop
    return _tarot_semaphore


def get_pool_runtime_status() -> dict[str, Any]:
    return {
        "npc": {
            "active": _npc_active,
            "waiting": _npc_waiting,
            "max_concurrency": NPC_API_MAX_CONCURRENCY,
            "queue_timeout_seconds": NPC_API_QUEUE_TIMEOUT_SECONDS,
        },
        "tarot": {
            "active": _tarot_active,
            "waiting": _tarot_waiting,
            "max_concurrency": TAROT_API_MAX_CONCURRENCY,
            "queue_timeout_seconds": TAROT_API_QUEUE_TIMEOUT_SECONDS,
        },
        "priority_waiters": _priority_waiters,
    }


async def _chat(
    messages: list[dict[str, str]],
    temperature: float = 0.1,
    *,
    timeout: float = 20,
    max_tokens: int | None = None,
    pool: str = "judge",
    model: str | None = None,
    validator: Callable[[str], bool] | None = None,
) -> str | dict[str, str]:
    global _npc_active, _npc_waiting, _tarot_active, _tarot_waiting, _priority_waiters
    pool = _pool_name(pool)
    if pool == TAROT_POOL_NAME:
        model = TAROT_AUTO_MODEL if model is None else model
        if not isinstance(model, str) or model not in TAROT_ALLOWED_MODELS:
            raise ValueError("本站托管解读仅支持自动渠道")
    if pool in NPC_POOL_NAMES:
        semaphore = _npc_limit_semaphore()
        _npc_waiting += 1
        try:
            await asyncio.wait_for(
                semaphore.acquire(), timeout=NPC_API_QUEUE_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=503, detail="NPC 通道繁忙，请稍后再试") from exc
        finally:
            _npc_waiting -= 1
        _npc_active += 1
        try:
            return await _chat_from_pool(
                messages,
                temperature,
                timeout=timeout,
                max_tokens=max_tokens,
                pool=pool,
                model=model,
                validator=validator,
            )
        finally:
            _npc_active -= 1
            semaphore.release()

    if pool == TAROT_POOL_NAME:
        semaphore = _tarot_limit_semaphore()
        _tarot_waiting += 1
        try:
            await asyncio.wait_for(
                semaphore.acquire(), timeout=TAROT_API_QUEUE_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=503, detail="塔罗解读通道繁忙，请稍后再试") from exc
        finally:
            _tarot_waiting -= 1
        _tarot_active += 1
        try:
            return await _chat_from_pool(
                messages,
                temperature,
                timeout=timeout,
                max_tokens=max_tokens,
                pool=pool,
                model=model,
                validator=validator,
            )
        finally:
            _tarot_active -= 1
            semaphore.release()

    _priority_waiters += 1
    try:
        return await _chat_from_pool(
            messages,
            temperature,
            timeout=timeout,
            max_tokens=max_tokens,
            pool=pool,
            model=model,
            validator=validator,
        )
    finally:
        _priority_waiters -= 1


@api_costs.count_pool_switches
async def _chat_from_pool(
    messages: list[dict[str, str]],
    temperature: float,
    *,
    timeout: float,
    max_tokens: int | None,
    pool: str,
    model: str | None = None,
    validator: Callable[[str], bool] | None = None,
) -> str | dict[str, str]:
    _cost_pool.set(pool)
    errors: list[str] = []
    attempted_nodes: set[str] = set()
    last_rejection: CompletionRejected | None = None
    available = await _configs(pool, model=model)
    if not available:
        matching = await _matching_configs(pool, model=model)
        if matching:
            logger.warning("%s configs are cooling or already probing", pool)
        else:
            logger.warning("%s has no enabled API configs", pool)
        detail = (
            "NPC 通道繁忙，请稍后再试" if pool in NPC_POOL_NAMES
            else "塔罗解读通道暂时不可用，请稍后再试" if pool == TAROT_POOL_NAME and matching
            else "塔罗解读通道未配置" if pool == TAROT_POOL_NAME
            else "裁判暂时不可用，请稍后再试"
        )
        raise HTTPException(status_code=503, detail=detail)
    layers: dict[int, list[dict[str, Any]]] = {}
    for cfg in sorted(available, key=lambda item: (int(item.get("priority") or 0), int(item["id"]))):
        layers.setdefault(int(cfg.get("priority") or 0), []).append(cfg)

    for priority, candidates in layers.items():
        if len(attempted_nodes) >= MAX_COMPLETION_ATTEMPTS:
            break
        start = await _layer_start(pool, priority, len(candidates))
        for i in range(len(candidates)):
            if len(attempted_nodes) >= MAX_COMPLETION_ATTEMPTS:
                break
            cfg = candidates[(start + i) % len(candidates)]
            cid = int(cfg["id"])
            node = _node_key(cfg)
            if node in attempted_nodes:
                continue
            config_lock = _config_lock(cfg)
            # NPC work never queues behind a busy shared node and never starts
            # while a judge/hint request is trying to acquire capacity. A
            # request already in flight is allowed to finish normally.
            if pool in NPC_POOL_NAMES and (
                _priority_waiters > 0 or config_lock.locked()
            ):
                continue
            async with config_lock:
                is_probe = _claim_attempt(node)
                if is_probe is None:
                    continue
                attempted_nodes.add(node)
                try:
                    payload: dict[str, Any] = {
                        "model": cfg["model"],
                        "messages": messages,
                        "temperature": temperature,
                    }
                    if _is_openrouter_gpt_oss(cfg):
                        payload["reasoning"] = {"effort": "low", "exclude": True}
                    request_max_tokens = _request_max_tokens(cfg, max_tokens)
                    if request_max_tokens is not None:
                        payload["max_tokens"] = request_max_tokens
                    request = _post_chat_completion(cfg, payload, timeout, validator=validator)
                    node_timeout = DEEPSEEK_V4_NODE_TIMEOUT if _is_official_deepseek_v4(cfg) else timeout
                    resp = await asyncio.wait_for(request, timeout=node_timeout)
                    text = _completion_text(resp, validator)
                except asyncio.CancelledError:
                    _release_probe(node)
                    raise
                except CompletionRejected as exc:
                    # Do not clear an existing cooldown/failure history or mark
                    # success. A content-specific refusal only excludes this
                    # physical node for this request, including alias rows.
                    _release_probe(node)
                    last_rejection = exc
                    errors.append(f"config_id={cid}: {exc}")
                    logger.warning("%s completion rejected config_id=%s reason=%s; trying fallback", pool, cid, exc)
                    continue
                except ProviderDailyCallsUnavailable as exc:
                    _release_probe(node)
                    errors.append(str(exc))
                    continue
                except Exception as exc:
                    error = _record_failure(node, exc, was_probe=is_probe)
                    errors.append(f"{cfg.get('name')}: {error}")
                    continue
                _record_success(node)
                if pool == TAROT_POOL_NAME:
                    return {"content": text.strip(), "model": cfg["model"]}
                return text.strip()
    logger.warning("%s chat failed across configs (attempts=%s limit=%s): %s",
                   pool, len(attempted_nodes), MAX_COMPLETION_ATTEMPTS, "; ".join(errors))
    detail = (
        "NPC 通道繁忙，请稍后再试"
        if pool in NPC_POOL_NAMES
        else "塔罗解读通道暂时不可用，请稍后再试"
        if pool == TAROT_POOL_NAME
        else "裁判暂时不可用，请稍后再试"
    )
    if last_rejection is not None:
        raise CompletionValidationExhausted(detail, last_rejection.text)
    raise HTTPException(status_code=503, detail=detail)


async def _npc_chat(
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 512,
    timeout: float = 20,
    pool: str,
) -> str:
    """Internal compact NPC completion entry point; it is not an HTTP route."""
    if (
        not isinstance(messages, list)
        or not 1 <= len(messages) <= NPC_CHAT_MAX_MESSAGES
    ):
        raise ValueError(f"messages 必须包含 1–{NPC_CHAT_MAX_MESSAGES} 条消息")
    compact: list[dict[str, str]] = []
    for message in messages:
        if not isinstance(message, dict) or set(message) != {"role", "content"}:
            raise ValueError("每条 NPC message 只能包含 role 和 content")
        role = message.get("role")
        content = message.get("content")
        if role not in {"system", "user", "assistant"}:
            raise ValueError("NPC message role 无效")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("NPC message content 不能为空")
        content = content.strip()
        compact.append({"role": role, "content": content})
    if (
        isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or not 1 <= max_tokens <= 4096
    ):
        raise ValueError("max_tokens 必须是 1–4096 的整数")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 1 <= timeout <= 60
    ):
        raise ValueError("timeout 必须在 1–60 秒之间")
    return await _chat(
        compact,
        temperature=0.3,
        timeout=float(timeout),
        max_tokens=max_tokens,
        pool=pool,
    )


async def npc_decision_chat(
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 512,
    timeout: float = 20,
) -> str:
    """Internal compact NPC decision completion entry point."""
    return await _npc_chat(
        messages,
        max_tokens=max_tokens,
        timeout=timeout,
        pool="npc_decision",
    )


async def npc_speech_chat(
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 512,
    timeout: float = 20,
) -> str:
    """Internal compact NPC speech completion entry point."""
    return await _npc_chat(
        messages,
        max_tokens=max_tokens,
        timeout=timeout,
        pool="npc_speech",
    )


async def npc_chat(
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 512,
    timeout: float = 20,
) -> str:
    """Backward-compatible alias for the former generic NPC decision entry."""
    return await npc_decision_chat(
        messages,
        max_tokens=max_tokens,
        timeout=timeout,
    )


async def tarot_reading_chat(
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 4096,
    timeout: float = 90,
    model: str = TAROT_AUTO_MODEL,
) -> dict[str, str]:
    """Internal ARCANUM completion entry; accepts only bounded canonical prompts."""
    if not isinstance(messages, list) or not 1 <= len(messages) <= 4:
        raise ValueError("messages 必须包含 1–4 条消息")
    canonical: list[dict[str, str]] = []
    total_length = 0
    for message in messages:
        if not isinstance(message, dict) or set(message) != {"role", "content"}:
            raise ValueError("每条 Tarot message 只能包含 role 和 content")
        role = message.get("role")
        content = message.get("content")
        if role not in {"system", "user", "assistant"}:
            raise ValueError("Tarot message role 无效")
        if not isinstance(content, str) or not content.strip() or len(content) > 50_000:
            raise ValueError("Tarot message content 无效")
        total_length += len(content)
        canonical.append({"role": role, "content": content.strip()})
    if total_length > 60_000:
        raise ValueError("Tarot messages 总长度过长")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= 8192:
        raise ValueError("max_tokens 必须是 1–8192 的整数")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 5 <= timeout <= 120:
        raise ValueError("timeout 必须在 5–120 秒之间")
    if not isinstance(model, str) or model not in TAROT_ALLOWED_MODELS:
        raise ValueError("本站托管解读仅支持自动渠道")
    return await _chat(
        canonical,
        temperature=0.8,
        timeout=float(timeout),
        max_tokens=max_tokens,
        pool=TAROT_POOL_NAME,
        model=model,
    )


async def list_models(cfg: dict[str, Any]) -> dict[str, Any]:
    api_key = (cfg.get("api_key") or "").strip()
    api_url = (cfg.get("api_url") or "").strip()
    if not api_url or not api_key:
        return {"success": False, "models": [], "message": "配置缺少 API Key 或接口地址"}

    try:
        async with httpx.AsyncClient(timeout=45) as client:
            resp = await client.get(
                _models_endpoint(api_url),
                headers={"Authorization": f"Bearer {api_key}"},
            )
            try:
                raw = resp.json()
            except Exception:
                raw = {"_raw_text": (resp.text or "")[:4000]}
            if resp.status_code >= 400:
                return {
                    "success": False,
                    "models": [],
                    "raw": raw,
                    "http_status": resp.status_code,
                    "message": f"拉取失败: HTTP {resp.status_code}",
                }
            data = raw.get("data") if isinstance(raw, dict) else raw
            if not isinstance(data, list):
                return {
                    "success": False,
                    "models": [],
                    "raw": raw,
                    "http_status": resp.status_code,
                    "message": "模型列表格式错误",
                }
            models: list[str] = []
            for item in data:
                model_id = item.get("id") if isinstance(item, dict) else item
                if isinstance(model_id, str) and model_id.strip():
                    models.append(model_id.strip())
            models = sorted(set(models))
            return {
                "success": True,
                "models": models,
                "raw": raw,
                "http_status": resp.status_code,
                "message": f"拉取成功，共 {len(models)} 个模型",
            }
    except Exception as exc:
        return {"success": False, "models": [], "message": f"拉取请求失败: {exc}"}


async def _chat_validated(
    messages: list[dict[str, str]],
    validator: Callable[[str], bool],
    **chat_kwargs: Any,
) -> str | None:
    try:
        return await _chat(messages, validator=validator, **chat_kwargs)
    except CompletionValidationExhausted:
        return None


# Upstream error fields can contain credentials even when named "type" or "code".
# Only render recognized identifiers and local descriptions, never arbitrary text.
_TEST_MAX_TOKENS = 1024
_TEST_ERROR_IDS = frozenset({
    "invalid_request_error", "authentication_error", "invalid_api_key", "permission_denied",
    "permission_error", "rate_limit_error", "rate_limit_exceeded", "too_many_requests",
    "insufficient_quota", "insufficient_balance", "model_not_found", "invalid_model",
    "context_length_exceeded", "content_policy_violation", "server_error", "api_error",
    "upstream_error", "service_unavailable", "overloaded_error", "new_api_error",
    "invalid_parameter", "invalid_value", "billing_error", "timeout",
    "400", "401", "403", "404", "408", "429", "500", "502", "503", "504",
    "1113", "1211", "1301", "1302", "1303", "1305",
})
_TEST_ERROR_HINTS = (
    (r"quota|insufficient.balance|额度|余额", "上游额度或余额不足"),
    (r"rate.limit|too many requests|限流|请求过于频繁", "上游限制了请求频率"),
    (r"invalid.*(?:api.key|token)|incorrect api key|authentication|鉴权|密钥无效", "上游鉴权失败"),
    (r"model.*(?:not found|does not exist|unavailable)|模型不存在|无可用渠道", "上游模型不可用"),
    (r"context.length|context window|maximum context|上下文长度", "请求超过上游上下文限制"),
    (r"max.tokens|output.token.limit|输出截断", "上游报告输出 token 限制"),
    (r"unsupported parameter|unknown parameter|不支持的参数", "上游不支持请求参数"),
    (r"timed?.?out|timeout|超时", "上游请求超时"),
)


def _test_upstream_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return ""
    error = body.get("error", body) if isinstance(body, dict) else None
    if isinstance(error, str):
        error = {"message": error}
    if not isinstance(error, dict):
        return ""
    details = []
    for field, label in (("type", "类型"), ("code", "错误码")):
        value = error.get(field)
        if isinstance(value, (str, int)) and str(value) in _TEST_ERROR_IDS:
            details.append(f"{label} {value}")
    message = error.get("message")
    if isinstance(message, str):
        for pattern, hint in _TEST_ERROR_HINTS:
            if re.search(pattern, message[:1024], re.I):
                details.append(hint)
                break
    return " · ".join(details)


async def test_config(cfg: dict[str, Any]) -> dict[str, Any]:
    api_key = (cfg.get("api_key") or "").strip()
    api_url = (cfg.get("api_url") or "").strip()
    model = (cfg.get("model") or "").strip()
    t0 = time.perf_counter()
    response = None

    def failure(detail: str) -> dict[str, Any]:
        status = response.status_code if response is not None else None
        return {
            "success": False,
            "message": f"HTTP {status} · {detail}" if status is not None else detail,
            "data": {
                "error_detail": detail,
                "http_status": status,
                "llm_ms": int((time.perf_counter() - t0) * 1000),
            },
        }

    if not api_url or not api_key:
        return failure("配置缺少 API Key 或接口地址")
    if not model:
        return failure("请先填写模型名再测试")

    reply = ""

    def validate(received: httpx.Response) -> None:
        nonlocal response, reply
        response = received
        if not received.is_error:
            body = received.json()
            if isinstance(body, dict) and body.get("error"):
                raise ValueError("upstream error envelope")
            reply = _completion_text(received)

    messages = [
        {"role": "system", "content": "你是连通性测试助手。"},
        {"role": "user", "content": "请只回复：测试成功"},
    ]
    try:
        async with httpx.AsyncClient(timeout=45) as client:
            response = await _send_chat_completion(
                client, api_url, api_key, {
                    "model": model,
                    "messages": messages,
                    "temperature": 0.1,
                    "max_tokens": _TEST_MAX_TOKENS,
                }, cfg=cfg, pool="test", validate=validate,
            )
        if response.is_error:
            return failure(_test_upstream_detail(response) or "上游接口返回 HTTP 错误")
        return {
            "success": True, "message": "测试成功",
            "data": {
                "reply": "测试成功" if reply == "测试成功" else "已收到模型的文本回复",
                "http_status": response.status_code,
                "llm_ms": int((time.perf_counter() - t0) * 1000),
            },
        }
    except (httpx.TimeoutException, asyncio.TimeoutError):
        return failure("等待上游接口超时")
    except httpx.HTTPStatusError:
        return failure("上游接口返回非成功 HTTP 状态")
    except httpx.RequestError:
        return failure("无法完成与上游接口的网络连接")
    except ProviderDailyCallsUnavailable as exc:
        return failure(str(exc))  # Local quota guard supplies fixed, credential-free messages.
    except CompletionRejected:
        return failure("上游拒绝了测试请求")
    except Exception as exc:
        if isinstance(exc, RuntimeError) and exc.args == ("response truncated due to max_tokens",):
            return failure(f"上游输出达到 max_tokens（{_TEST_MAX_TOKENS}），回复被截断")
        if isinstance(exc, RuntimeError) and exc.args == ("empty response content",):
            return failure("上游未返回文本回复")
        if response is not None:
            return failure(_test_upstream_detail(response) or "上游响应格式无效")
        return failure("未取得有效的上游响应，请检查接口地址和配置")


SYSTEM_BUSY_NOTICE = "【系统提示】系统开小差了，请再次提问"
_ASK_CHOICES = {"是", "不是", "无关", "不相关", "没有关联", "是也不是"}
_ASK_MAPPING = {
    "是": "yes",
    "不是": "no",
    "无关": "unrelated",
    "不相关": "unrelated",
    "没有关联": "unrelated",
    "是也不是": "partial",
}
_CLUE_PREFIX = "【线索公布】"
_CLUE_SUFFIX = "【线索公布结束】"


def _ask_first_line_valid(text: str) -> bool:
    lines = [line for line in _strip_code_fence(text).splitlines() if line.strip()]
    return bool(lines) and lines[0].strip() in _ASK_CHOICES


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def _extract_clue_from_ask(text: str) -> str | None:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(_CLUE_PREFIX):
            clue_lines = [stripped[len(_CLUE_PREFIX) :].strip()]
            for next_line in lines[index + 1 :]:
                next_stripped = next_line.strip()
                if not next_stripped:
                    continue
                if next_stripped.startswith("【"):
                    break
                clue_lines.append(next_stripped)
            content = "\n".join(line for line in clue_lines if line).strip()
            return content or None
    return None


def _extract_clue_from_answer(answer: str, triggered_clue: str | None = None) -> str | None:
    clue = (triggered_clue or "").strip()
    if not clue or clue == _CLUE_PREFIX:
        return None

    segments: list[str] = []
    search_start = 0
    while True:
        marker_index = answer.find(_CLUE_PREFIX, search_start)
        if marker_index < 0:
            break
        clue_start = marker_index + len(_CLUE_PREFIX)
        suffix_index = answer.find(_CLUE_SUFFIX, clue_start)
        if suffix_index >= 0:
            content = answer[clue_start:suffix_index].strip()
            search_start = suffix_index + len(_CLUE_SUFFIX)
        else:
            content = _extract_legacy_clue_segment(answer[clue_start:])
            search_start = clue_start + len(content)
        if content:
            segments.append(content)
    if not segments:
        return None
    normalized_clue = re.sub(r"\s+", "", clue)
    for segment in segments:
        if re.sub(r"\s+", "", segment) == normalized_clue:
            return segment
    return None


def _extract_legacy_clue_segment(clue_text: str) -> str:
    clue_lines: list[str] = []
    for line in clue_text.splitlines():
        stripped = line.strip()
        if not stripped:
            if clue_lines:
                clue_lines.append("")
            continue
        if stripped.startswith("【"):
            break
        clue_lines.append(stripped)
    return "\n".join(clue_lines).strip()


@measure_judge
async def judge_ask(
    surface: str, answer: str, question: str, history: list[str] | None = None
) -> dict[str, str | None]:
    has_clue = "【线索公布】" in answer
    system = await _get_judge_prompt()
    if has_clue:
        clue_prompt = await _get_judge_prompt_clue()
        if clue_prompt:
            system = system + "\n\n" + clue_prompt
    ask_instruction = (
        "本次请求类型是普通提问判定。第一行必须且只能是以下之一："
        "是、不是、无关、是也不是。不要输出 yes/no/unrelated/partial，"
        "不要输出通关格式。"
        "只判定【本次唯一需要判定的问题】；上文不得作为待判内容，"
        "仅用于理解代词、省略语和上下文指代。事实判断仍须依据汤面、汤底独立完成，"
        "不得把历史问题中的假设当作已确认事实。"
        "汤底中依提问语义触发的特殊规则也只针对本次问题独立判断，不继承前一题的判定或状态。"
    )
    if has_clue:
        ask_instruction += (
            "若触发线索，第二行必须输出【线索公布】并逐字复制汤底对应线索的完整具体内容；"
            "仅输出空的【线索公布】视为未触发。实际公布内容会从汤底的"
            "【线索公布】与【线索公布结束】之间读取。"
        )
    context = "\n".join(f"{i}. {text}" for i, text in enumerate((history or [])[-3:], 1)) or "（无）"
    messages = [
        {"role": "system", "content": system},
        {"role": "system", "content": ask_instruction},
        {
            "role": "user",
            "content": (
                "请判定下面的玩家问题。\n"
                f"汤面：{surface}\n"
                f"汤底：{answer}\n"
                f"【上文，仅用于理解指代】\n{context}\n"
                f"【本次唯一需要判定的问题】\n{question}"
            ),
        },
    ]
    text = await _chat_validated(messages, _ask_first_line_valid)
    if text is None:
        return {
            "judgment": "unrelated",
            "clue": None,
            "content_override": SYSTEM_BUSY_NOTICE,
        }
    first_line = next(line.strip() for line in _strip_code_fence(text).splitlines() if line.strip())
    clue = _extract_clue_from_ask(text)
    if not has_clue:
        clue = None
    elif clue is not None:
        clue = _extract_clue_from_answer(answer, clue)
    return {
        "judgment": _ASK_MAPPING[first_line],
        "clue": clue,
    }


def _parse_guess_result(text: str) -> dict[str, Any] | None:
    cleaned = _strip_guess_preamble(_strip_code_fence(text))
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if len(lines) < 2 or lines[0] not in {"【通关】", "【未通关】"}:
        return None
    score_match = re.search(r"\d+", lines[1])
    if not score_match:
        return None
    answer_text = None
    marker = "【汤底】"
    marker_idx = cleaned.find(marker)
    if marker_idx >= 0:
        answer_text = cleaned[marker_idx + len(marker) :].strip() or None
    return {
        "success": lines[0] == "【通关】",
        "score": int(score_match.group(0)),
        "answer": answer_text,
    }


def _strip_guess_preamble(text: str) -> str:
    markers = [idx for marker in ("【通关】", "【未通关】") if (idx := text.find(marker)) >= 0]
    if not markers:
        return text.strip()
    return text[min(markers) :].strip()


def _strip_json_fence(text: str) -> str:
    stripped = _strip_code_fence(text).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start >= 0 and end >= start:
        return stripped[start : end + 1]
    return stripped


def _extract_core_conditions(answer: str) -> list[str]:
    marker = "【通关判定条件】"
    idx = answer.find(marker)
    if idx < 0:
        return []
    section = answer[idx + len(marker) :]
    next_marker = re.search(r"\n【[^】]+】", section)
    if next_marker:
        section = section[: next_marker.start()]
    conditions: list[str] = []
    current: list[str] = []
    for raw_line in section.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.match(r"^\d+[\.\、]", line):
            if current:
                conditions.append(" ".join(current).strip())
            current = [re.sub(r"^\d+[\.\、]\s*", "", line)]
        elif current:
            current.append(line)
    if current:
        conditions.append(" ".join(current).strip())
    return [item for item in conditions if item]


def _parse_guess_json(text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(_strip_json_fence(text))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    try:
        score = int(data.get("score"))
        missing_core_count = int(data.get("missing_core_count"))
    except Exception:
        return None
    success = bool(data.get("success"))
    if not 0 <= score <= 100 or missing_core_count < 0:
        return None
    core_checks = data.get("core_checks")
    if not isinstance(core_checks, list):
        return None
    public_answer = data.get("public_answer")
    if public_answer is not None and not isinstance(public_answer, str):
        return None
    if missing_core_count >= 3:
        success = False
        if not 0 <= score <= 39:
            score = 39
    elif missing_core_count == 2:
        success = False
        if not 40 <= score <= 59:
            score = 59
    elif missing_core_count == 1:
        score = max(60, min(score, 79))
        success = score >= 75
    else:
        success = True
        if not 75 <= score <= 100:
            score = 75
    return {
        "success": success,
        "score": score,
        "missing_core_count": missing_core_count,
        "core_checks": core_checks,
        "answer": public_answer.strip() if isinstance(public_answer, str) and public_answer.strip() else None,
        "raw_json": data,
    }


def _is_local_question_guess(guess: str) -> bool:
    text = guess.strip()
    if not text:
        return True
    if len(text) > 120 or "\n" in text:
        return False
    if text.endswith(("?", "？", "吗", "呢")):
        return True
    question_words = ("是不是", "是否", "有没有", "会不会", "难道")
    return any(word in text for word in question_words)


@measure_judge
async def judge_guess(surface: str, answer: str, guess: str) -> dict[str, Any]:
    if _is_local_question_guess(guess):
        return {
            "success": False,
            "score": 0,
            "missing_core_count": None,
            "answer": None,
            "raw_json": {
                "success": False,
                "score": 0,
                "missing_core_count": None,
                "core_checks": [],
                "reason": "玩家提交内容是单句问句或局部确认，不是完整汤底猜测。",
            },
            "raw_response": None,
            "request_messages": None,
        }
    core_conditions = _extract_core_conditions(answer)
    condition_text = "\n".join(f"{idx}. {item}" for idx, item in enumerate(core_conditions, start=1))
    messages = [
        {
            "role": "system",
            "content": (
                await _get_judge_prompt_guess()
                + "\n\n你现在必须返回严格 JSON，不要返回 Markdown，不要返回【通关】/【未通关】文本。"
                "所有后台核对只允许放在 JSON 字段中，前端不会看到这些字段。"
            ),
        },
        {
            "role": "system",
            "content": (
                "本次请求类型是猜测汤底，不是普通提问。"
                "如果玩家内容只是单个事实确认、是非问题、局部追问、或没有尝试还原完整故事，"
                "必须判定 success=false。"
                "逐条判断 core_conditions 中每一条是否被玩家猜测明确盘出；missing_core_count >= 2 时必须判定 success=false。"
                "score 必须遵守：missing_core_count >= 3 时只能 0-39；missing_core_count == 2 时只能 40-59；"
                "missing_core_count == 1 时只能 60-79，只有 score >= 75 才允许 success=true；"
                "missing_core_count == 0 且 score >= 75 才允许 success=true。"
                "success=true 时 public_answer 必须输出面向玩家的完整汤底；success=false 时 public_answer 必须为 null。"
                "只输出以下 JSON 对象："
                '{"success":false,"score":0,"missing_core_count":0,'
                '"core_checks":[{"id":1,"passed":false,"reason":"..."}],'
                '"public_answer":null}'
            ),
        },
        {
            "role": "user",
            "content": (
                "请评估下面的玩家汤底猜测。\n"
                f"汤面：{surface}\n"
                f"完整汤底：{answer}\n"
                f"core_conditions：\n{condition_text or '本题未显式提供通关判定条件，请按完整汤底主干严格判定。'}\n"
                f"玩家猜测：{guess}"
            ),
        },
    ]
    raw_text = None
    async with _guess_lock:
        try:
            raw_text = await _chat(messages, validator=lambda value: _parse_guess_json(value) is not None)
        except CompletionValidationExhausted as exc:
            raw_text = exc.last_response
        else:
            parsed = _parse_guess_json(raw_text)
            if parsed is not None:
                return parsed | {
                    "raw_response": raw_text,
                    "request_messages": messages,
                }
    return {
        "success": False,
        "score": 0,
        "missing_core_count": None,
        "answer": None,
        "error": SYSTEM_BUSY_NOTICE,
        "raw_response": raw_text,
        "request_messages": messages,
    }


_PRIVATE_ANSWER_HEADINGS = frozenset({
    "核心判定引擎", "特殊机制适配", "本题专属判定干预", "通关判定条件",
    "专属提示线索池", "可用提示线索", "致命错误检查", "裁判专用配置",
    "隐藏后台设定",
})


def _answer_heading(line: str) -> tuple[str, int] | None:
    """Recognize section headings, never keywords embedded in story prose."""
    text = re.sub(r"^\s*[-*+]\s+", "", line).strip()
    markdown = re.match(r"^(#{1,6})\s+", text)
    level = len(markdown[1]) if markdown else 2
    if markdown:
        text = text[markdown.end():]
    text = text.replace("**", "").strip()
    outline = re.match(r"^[一二三四五六七八九十]+[、．.]\s*", text)
    if outline:
        level = 1
        text = text[outline.end():]
    bracket = re.match(r"^【([^】]+)】", text)
    title = bracket[1] if bracket else text.rstrip("：: #")
    title = re.sub(r"[（(][^）)]*[）)]$", "", title).strip()
    if bracket or markdown or outline or title in _PRIVATE_ANSWER_HEADINGS:
        return title, level
    return None


def public_answer_from_full_answer(answer: str) -> str:
    # The explicit legacy marker still makes the entire tail private.
    answer = answer.split("【隐藏后台设定】", 1)[0]
    public_lines = []
    private_level = None
    for line in answer.splitlines():
        heading = _answer_heading(line)
        if heading:
            title, level = heading
            if private_level is not None and level <= private_level:
                private_level = None
            if title in _PRIVATE_ANSWER_HEADINGS:
                private_level = min(private_level, level) if private_level is not None else level
        if private_level is None:
            public_lines.append(line)
    return "\n".join(public_lines).strip()


def _recent_user_utterances(game_log: list[dict[str, Any]], limit: int = 60) -> list[dict[str, Any]]:
    utterances: list[dict[str, Any]] = []
    for log in game_log:
        if not log.get("player_id"):
            continue
        if log.get("type") not in {"ask", "guess"}:
            continue
        content = str(log.get("content") or "").strip()
        if not content:
            continue
        item: dict[str, Any] = {
            "type": log.get("type"),
            "content": content,
        }
        if log.get("username"):
            item["username"] = log.get("username")
        if log.get("type") == "ask" and log.get("judgment"):
            item["judgment"] = log.get("judgment")
        utterances.append(item)
    return utterances[-limit:]


async def generate_hint(surface: str, answer: str, game_log: list[dict[str, Any]]) -> str | None:
    recent_records = _recent_user_utterances(game_log, limit=60)
    previous_hints = [
        log["hint_text"] for log in game_log
        if log.get("hint_text") and log.get("judgment") != "auto_hint"
    ]
    hint_system_content = (
        "本次请求类型是用户申请提示。不要执行线索汤专用特殊规则，"
        "不要输出【线索公布】，不要泄露完整汤底。"
        "只给一个基于汤面、汤底和已问记录的温和提示。"
        "可以根据用户偏离的方向适当引导，但不能直接提示答案。"
        "必须以【提示】开头，总字数不超过 30 字，必须是无标点的一句话。"
        "即使无法生成更具体的提示，也不要空回复，必须按格式给出一个低剧透的观察方向。"
    )
    if previous_hints:
        numbered_list = "\n".join(
            f"{index}. {hint}" for index, hint in enumerate(previous_hints, start=1)
        )
        hint_system_content += (
            "\n\n已经提供过以下提示，请避免重复；不得为追求新方向虚构事实：\n"
            f"{numbered_list}"
        )
    messages = [
        {"role": "system", "content": await _get_judge_prompt_hint()},
        {
            "role": "system",
            "content": hint_system_content,
        },
        {
            "role": "user",
            "content": (
                "用户申请提示。\n"
                f"汤面：{surface}\n"
                f"汤底：{answer}\n"
                f"最近60条玩家记录（提问与猜汤底）：{json.dumps(recent_records, ensure_ascii=False)}"
            ),
        },
    ]
    text = await _chat_validated(
        messages,
        _valid_hint_response,
        timeout=12,
        max_tokens=1024,
        pool="hint",
    )
    if text is None:
        return None
    return text.strip()[len("【提示】") :].strip()


def _valid_hint_response(value: str) -> bool:
    text = value.strip()
    if not text.startswith("【提示】"):
        return False
    hint = text[len("【提示】") :].strip()
    if len(hint) < 7:
        return False
    if len(hint) > 120:
        return False
    if "【线索公布】" in hint:
        return False
    dangling_suffixes = (
        "的", "了", "是", "在", "和", "与", "把", "被", "从", "向", "对", "将", "让",
        "但", "而", "要", "会", "能", "到", "给", "用", "为", "去", "来", "着", "得",
        "地", "之", "其", "所", "以", "及", "或", "且", "因", "由", "于", "中", "里",
    )
    return not hint.endswith(dangling_suffixes)


async def generate_puzzle(style: str = "horror") -> dict[str, str]:
    prompt = await _get_generate_prompt()
    style_desc = STYLE_DESCRIPTIONS.get(style, STYLE_DESCRIPTIONS["horror"])
    prompt = prompt.replace("{style_description}", style_desc)
    prompt = (
        f"{prompt}\n\n"
        "本次返回的 JSON 必须包含 title、surface、answer 三个字段；"
        f"title 是单独题目标题，不是汤面，不超过 {TITLE_LIMIT} 字；surface 不超过 {SURFACE_LIMIT} 字；answer 不超过 {ANSWER_LIMIT} 字。"
    )
    text = await _chat(
        [
            {"role": "system", "content": prompt},
            {"role": "user", "content": "请按系统提示生成题目，只返回 JSON。"},
        ],
        temperature=0.8,
    )
    try:
        start = text.find("{")
        end = text.rfind("}") + 1
        data = json.loads(text[start:end])
        return {
            "title": str(data.get("title") or "")[:TITLE_LIMIT],
            "surface": str(data["surface"])[:SURFACE_LIMIT],
            "answer": str(data["answer"])[:ANSWER_LIMIT],
        }
    except Exception:
        raise HTTPException(status_code=502, detail="AI 生成结果格式错误") from None


async def scan_text(text: str) -> str | None:
    result = await _chat(
        [
            {"role": "system", "content": "判断文本是否含侮辱、骚扰、违法或明显违规内容。只返回 safe 或 unsafe:理由。"},
            {"role": "user", "content": f"待检测文本变量：{text[:1000]}"},
        ]
    )
    if result.lower().startswith("unsafe"):
        return result.split(":", 1)[-1].strip() or "疑似违规"
    return None

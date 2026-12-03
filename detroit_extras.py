"""Read-only MCP client for the Detroit author's story hut."""

import codecs
import http.client
import io
import json
import re
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit


ENDPOINT = urlsplit("https://detroit-extras-preview-20261116.d7kjvtpfc4.chatgpt.site/integrations/4399/reader")
KEY_FILE = Path("/etc/cedartoy/detroit-extras-bearer.key")
PROTOCOL = "2025-03-26"
MAX_BYTES = 1024 * 1024
IO_TIMEOUT = 6
CALL_TIMEOUT = 20
ACTIONS = {
    "list_original_afterstories": {"locale"},
    "read_original_afterstory": {"locale", "story_id", "page", "version"},
    "list_production_talks": {"locale"},
    "read_production_talk": {"locale", "id"},
}


class ExtrasError(ValueError):
    """Invalid reader arguments. Messages are safe to show to players."""


class UpstreamError(Exception):
    """Safe transport or protocol error, without upstream text or headers."""


class _SessionExpired(UpstreamError):
    pass


def _validate(action, params):
    if not isinstance(action, str) or action not in ACTIONS:
        raise ExtrasError("未知的故事小屋操作。")
    if not isinstance(params, dict) or params.keys() - ACTIONS[action]:
        raise ExtrasError("故事小屋参数无效，请按 detroit Guide 填写。")
    if params.get("locale") not in ("zh-Hans", "zh-Hant"):
        raise ExtrasError("请传 locale（zh-Hans 或 zh-Hant）。")
    for field in ("story_id", "id"):
        if field in ACTIONS[action]:
            value = params.get(field)
            if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9_]{1,100}", value):
                raise ExtrasError(f"请传目录中的 {field}。")
    if "page" in params and (type(params["page"]) is not int or not 1 <= params["page"] <= 100):
        raise ExtrasError("page 须为 1 到 100 的整数。")
    if "version" in params and (not isinstance(params["version"], str) or len(params["version"]) > 100):
        raise ExtrasError("version 须为最多 100 字的字符串。")


def _bearer():
    try:
        with KEY_FILE.open("rb") as key:
            raw = key.read(8193)
    except OSError:
        raise UpstreamError("故事小屋服务凭据不可用。") from None
    token = raw.rstrip(b"\r\n")
    if len(raw) > 8192 or not re.fullmatch(rb"[A-Za-z0-9._~+/-]+=*", token):
        raise UpstreamError("故事小屋服务凭据不可用。")
    return token.decode("ascii")


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return min(left, IO_TIMEOUT)


def _chunks(response, deadline):
    size = 0
    while True:
        _remaining(deadline)
        chunk = response.read1(16384)
        if not chunk:
            if response.length:
                raise UpstreamError("故事小屋响应未传输完整。")
            return
        size += len(chunk)
        if size > MAX_BYTES:
            raise UpstreamError("故事小屋响应超过大小限制。")
        yield chunk


def _sse_lines(chunks):
    # Normalize CRLF, LF and CR even across reads. Only ASCII newlines frame
    # SSE events; Unicode line/paragraph separators can be author's text.
    decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8-sig")(), True)
    fragments = []
    for chunk in chunks:
        lines = decoder.decode(chunk).split("\n")
        for line in lines[:-1]:
            fragments.append(line)
            yield "".join(fragments)
            fragments.clear()
        fragments.append(lines[-1])
    fragments.append(decoder.decode(b"", final=True))
    yield from "".join(fragments).split("\n")[:-1]


def _messages(response, deadline):
    chunks = _chunks(response, deadline)
    media = response.getheader("Content-Type", "").partition(";")[0].strip().lower()
    if response.getheader("Content-Encoding", "identity").lower() != "identity":
        raise UpstreamError("故事小屋响应编码异常。")
    if media == "application/json":
        yield json.loads(b"".join(chunks).decode("utf-8-sig"))
    elif media == "text/event-stream":
        data = []
        event = ""
        for line in _sse_lines(chunks):
            if not line:
                if data and event in ("", "message"):
                    yield json.loads("\n".join(data))
                data.clear()
                event = ""
                continue
            field, _, value = line.partition(":")
            if field == "data":
                data.append(value.removeprefix(" "))
            elif field == "event":
                event = value.removeprefix(" ")
    else:
        raise UpstreamError("故事小屋响应类型异常。")


def _result(response, request_id, deadline):
    for packet in _messages(response, deadline):
        # 2025-03-26 permits batched messages and SSE notifications.
        for msg in packet if isinstance(packet, list) else [packet]:
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                raise UpstreamError("故事小屋 MCP 消息无效。")
            if "method" in msg or type(msg.get("id")) is not int or msg["id"] != request_id:
                continue
            if "error" in msg:
                raise UpstreamError("故事小屋 MCP 请求失败。")
            if isinstance(msg.get("result"), dict):
                return msg["result"]
    raise UpstreamError("故事小屋未返回匹配的 MCP 结果。")


def _request(headers, deadline, message=None):
    # HTTPSConnection sends only the explicit path/headers, with no redirect
    # handler, proxy discovery or cookie jar. No player context enters here.
    with closing(http.client.HTTPSConnection(ENDPOINT.hostname, timeout=_remaining(deadline))) as conn:
        if message is None:
            conn.request("DELETE", ENDPOINT.path, headers=headers)
        else:
            body = json.dumps({"jsonrpc": "2.0", **message}).encode("ascii")
            conn.request("POST", ENDPOINT.path, body, headers)
        with conn.getresponse() as response:
            if message is None:
                return  # Best-effort end of the transport session (405 is allowed).
            if response.status == 404 and "Mcp-Session-Id" in headers:
                raise _SessionExpired("故事小屋会话已过期。")
            if response.status != (200 if "id" in message else 202):
                raise UpstreamError(f"故事小屋服务返回 HTTP {response.status}。")
            if "id" not in message:
                return
            return _result(response, message["id"], deadline), response.getheader("Mcp-Session-Id")


def _call(action, params, token, deadline):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream", "Accept-Encoding": "identity"}
    init, session = _request(headers, deadline, {
        "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL, "capabilities": {},
                                                    "clientInfo": {"name": "CedarToy", "version": "1.0"}},
    })
    if session is not None:
        if not re.fullmatch(r"[!-~]{1,1024}", session):
            raise UpstreamError("故事小屋会话头无效。")
        headers["Mcp-Session-Id"] = session
    try:
        if init.get("protocolVersion") != PROTOCOL:
            raise UpstreamError("故事小屋 MCP 协议版本不兼容。")
        headers["MCP-Protocol-Version"] = PROTOCOL
        caps = init.get("capabilities")
        if not isinstance(caps, dict) or not isinstance(caps.get("tools"), dict):
            raise UpstreamError("故事小屋未提供工具能力。")
        _request(headers, deadline, {"method": "notifications/initialized"})
        result, _ = _request(headers, deadline, {
            "id": 2, "method": "tools/call", "params": {"name": action, "arguments": params},
        })
        if (not isinstance(result.get("content"), list)
                or not all(isinstance(block, dict) and isinstance(block.get("type"), str) for block in result["content"])
                or type(result.get("isError", False)) is not bool):
            raise UpstreamError("故事小屋工具结果无效。")
        # A misconfigured upstream may echo Authorization even in a successful
        # tool result. Check the decoded object, including metadata and keys.
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if token.encode("ascii") in encoded:
            raise UpstreamError("故事小屋响应含服务凭据，已拦截。")
        return result
    except _SessionExpired:
        session = None
        raise
    finally:
        if session:
            try:
                _request(headers, min(deadline, time.monotonic() + 2))
            except (OSError, http.client.HTTPException):
                pass


def read(action, params):
    _validate(action, params)
    token = _bearer()
    deadline = time.monotonic() + CALL_TIMEOUT
    try:
        try:
            return _call(action, params, token, deadline)
        except _SessionExpired:
            return _call(action, params, token, deadline)
    except TimeoutError:
        raise UpstreamError("故事小屋请求超时。") from None
    except (OSError, http.client.HTTPException):
        raise UpstreamError("无法连接故事小屋服务。") from None
    except (ValueError, RecursionError):
        raise UpstreamError("故事小屋 MCP 响应格式异常。") from None

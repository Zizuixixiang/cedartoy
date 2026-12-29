"""Thin async edge for CedarToy MCP POST requests.

Nginx sends only candidate MCP POSTs here. Non-Duel requests are proxied byte-for-
byte to CedarToy. Duel calls use a short prepare/finalize handshake with CedarToy,
while the potentially long request goes directly from this ASGI process to Duel.
"""

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from cedar_backend import mcp_diagnostics, statistics_tech
from autochess_adapter import async_edge as autochess_edge
from contextlib import asynccontextmanager

import anyio
import httpx
from fastapi import FastAPI, Request
from starlette.responses import Response, StreamingResponse


CEDARTOY_ORIGIN = os.getenv("DUEL_GATEWAY_CEDARTOY_ORIGIN", "http://127.0.0.1:8002")
DUEL_ORIGIN = os.getenv("DUEL_GATEWAY_DUEL_ORIGIN", "http://127.0.0.1:8772")
SHARED_SECRET = os.getenv("DUEL_GATEWAY_SHARED_SECRET", "")
PREPARE_TIMEOUT_SECONDS = 5.0
DUEL_TIMEOUT_SECONDS = 55.0
# Covers CedarToy queue wait plus slow game backend calls.
PROXY_TIMEOUT_SECONDS = 95.0
MAX_INTERNAL_CONCURRENCY = 40
MAX_CEDARTOY_CONNECTIONS = 80

logger = logging.getLogger(__name__)


def _bounded_int_env(name, default, minimum, maximum):
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是 {minimum}–{maximum} 的整数") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} 必须是 {minimum}–{maximum} 的整数")
    return value


MAX_DUEL_CONCURRENCY = _bounded_int_env(
    "DUEL_GATEWAY_MAX_CONCURRENCY", 200, 100, 500
)
MAX_CONTINUOUS_WAIT_SECONDS = _bounded_int_env(
    "DUEL_GATEWAY_MAX_WAIT_SECONDS", 600, 60, 3600
)
KEEPALIVE_INTERVAL_SECONDS = _bounded_int_env(
    "DUEL_GATEWAY_KEEPALIVE_SECONDS", 12, 5, 30
)
WAIT_SLOT_RETRY_SECONDS = 0.25
WAIT_SLOT_MAX_RETRY_SECONDS = 2.0

HOP_BY_HOP_HEADERS = {
    b"connection",
    b"keep-alive",
    b"proxy-authenticate",
    b"proxy-authorization",
    b"proxy-connection",
    b"te",
    b"trailers",
    b"transfer-encoding",
    b"upgrade",
}
ROOT_MCP_PATHS = {"/", "/mcp", "/mcp/"}
RESERVED_SINGLE_SEGMENT_PATHS = {
    "/mbti",
    "/enneagram",
    "/dnd",
    "/love",
    "/ecr",
    "/twelve_affection", "/fwti", "/lbti", "/kuma", "/ipip_big_five",
    "/humanity",
    "/sins_virtues",
    "/duel",
    "/autochess",
    "/workkk",
    "/garden-cat",
    "/camping-plaza",
}


def _raw_path(request):
    raw = request.scope.get("raw_path")
    if isinstance(raw, bytes):
        return raw.decode("latin-1")
    return request.url.path


def _request_target(request):
    target = _raw_path(request)
    query = request.scope.get("query_string", b"")
    if query:
        target += "?" + query.decode("latin-1")
    return target


def _client_ip(request):
    forwarded_for = request.headers.get("x-forwarded-for", "")
    if forwarded_for:
        first = forwarded_for.split(",", 1)[0].strip()
        if first:
            return first
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip
    return request.client.host if request.client else "unknown"


def _is_root_mcp_path(path):
    if path in ROOT_MCP_PATHS:
        return True
    stripped = path.strip("/")
    return bool(
        stripped
        and "/" not in stripped
        and path not in RESERVED_SINGLE_SEGMENT_PATHS
    )


def _forward_request_headers(request):
    headers = [
        (key, value)
        for key, value in request.headers.raw
        if key.lower() not in HOP_BY_HOP_HEADERS | mcp_diagnostics.TRACE_HEADERS | {statistics_tech.HOP.lower().encode(), statistics_tech.OUTCOME.lower().encode()}
    ]
    if request.scope.get("measure_tool") and request.app.state.shared_secret:
        headers.append((statistics_tech.HOP.encode(), statistics_tech.hop_proof(request.app.state.shared_secret).encode()))
    trace = request.scope.get("mcp_diagnostic")
    if trace is not None:
        headers.extend((key.encode(), value.encode()) for key, value in
                       trace.forward_headers(request.app.state.shared_secret).items())
    return headers


async def _raw_http_request(client, method, url, *, body, headers, timeout, trace=None):
    outgoing = client.build_request(
        method,
        url,
        content=body,
        headers=headers,
        timeout=httpx.Timeout(timeout),
    )
    observed = trace is not None and trace.target
    if observed:
        trace.boundary("upstream_request_started")
    upstream = None
    try:
        upstream = await client.send(outgoing, stream=True)
        if observed:
            trace.boundary("upstream_headers_received")
            trace.delivery["upstream_http_status"] = upstream.status_code
            trace.delivery["upstream_trace_match"] = (
                upstream.headers.get(mcp_diagnostics.TRACE_ID_HEADER) == trace.fields["trace_id"])
            trace.delivery["upstream_body_bytes"] = 0
            trace.boundary("upstream_body_read_started")
        if upstream.is_stream_consumed:
            raw = upstream.content
        else:
            chunks = []
            async for chunk in upstream.aiter_raw():
                chunks.append(chunk)
                if observed:
                    trace.delivery["upstream_body_bytes"] += len(chunk)
            raw = b"".join(chunks)
        if observed:
            trace.delivery["upstream_body_bytes"] = len(raw)
            trace.boundary("upstream_body_read_complete")
        response_headers = [
            (key, value)
            for key, value in upstream.headers.raw
            if key.lower() not in HOP_BY_HOP_HEADERS
        ]
        return upstream.status_code, response_headers, raw
    except asyncio.CancelledError:
        if observed:
            trace.boundary("upstream_read_cancelled")
        raise
    except Exception:
        if observed:
            trace.boundary("upstream_read_failed")
        raise
    finally:
        if upstream is not None:
            await upstream.aclose()


def _raw_response(status_code, headers, body):
    response = Response(content=body, status_code=status_code)
    response.raw_headers = list(headers)
    return response


def _json_response(body, status_code=200):
    statistics_tech.answer(body)
    if body is None:
        return Response(
            status_code=status_code,
            headers={"Access-Control-Allow-Origin": "*"},
        )
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    return Response(
        content=raw,
        status_code=status_code,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Expose-Headers": "Mcp-Session-Id",
        },
    )


def _gateway_tool_error(request_id, message):
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "content": [
                {"type": "text", "text": f"【cedartoy服务错误】{message}"}
            ],
            "isError": True,
        },
    }


def _internal_headers(request, secret):
    headers = {
        "Content-Type": "application/json",
        "X-CedarToy-Gateway-Secret": secret,
        "X-CedarToy-Original-Path": _raw_path(request),
        "X-CedarToy-Client-IP": _client_ip(request),
        "User-Agent": request.headers.get("user-agent", ""),
    }
    authorization = request.headers.get("authorization")
    if authorization:
        headers["Authorization"] = authorization
    return headers


async def _internal_json_call(client, url, body, headers):
    status, _response_headers, raw = await _raw_http_request(
        client,
        "POST",
        url,
        body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        timeout=PREPARE_TIMEOUT_SECONDS,
    )
    if status >= 400:
        raise RuntimeError(f"CedarToy internal endpoint HTTP {status}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("CedarToy internal endpoint returned non-JSON") from exc
    if not isinstance(data, dict):
        raise RuntimeError("CedarToy internal endpoint returned invalid JSON")
    return data


async def _proxy_to_cedartoy(request, body):
    client = request.app.state.cedartoy_client
    trace = request.scope.get("mcp_diagnostic")
    status, headers, raw = await _raw_http_request(
        client,
        request.method,
        CEDARTOY_ORIGIN + _request_target(request),
        body=body,
        headers=_forward_request_headers(request),
        timeout=PROXY_TIMEOUT_SECONDS,
        trace=trace,
    )
    if trace is not None and len(raw) <= 65536:
        try:
            await asyncio.to_thread(trace.response, json.loads(raw))
        except Exception:
            pass
    # Internal correlation is never reflected to clients, including forged
    # headers from an upstream. Payload and ordinary response headers are intact.
    outcome = statistics_tech.OUTCOME.lower().encode()
    if request.scope.get("measure_tool"):
        marker = next((v for k,v in headers if k.lower() == outcome), None)
        if marker is not None:
            request.scope["statistics_call"].ok = marker == b"1"
        else:
            # Mixed-version rollout. The regular path receives the main handler's
            # outcome flag and needs no second parse of the response body.
            try:
                statistics_tech.answer(await asyncio.to_thread(json.loads, raw))
            except (ValueError, UnicodeError):
                pass
    headers = [(key, value) for key, value in headers
               if key.lower() not in mcp_diagnostics.TRACE_HEADERS | {outcome, statistics_tech.HOP.lower().encode()}]
    return _raw_response(status, headers, raw)


def _json_bytes(body):
    statistics_tech.answer(body)
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


async def _duel_backend_completion(client, backend_payload):
    backend_body = json.dumps(
        backend_payload, ensure_ascii=False
    ).encode("utf-8")
    try:
        status, _headers, raw = await _raw_http_request(
            client,
            "POST",
            DUEL_ORIGIN + "/mcp/play",
            body=backend_body,
            headers={"Content-Type": "application/json"},
            timeout=DUEL_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        return {"kind": "transport_error", "message": str(exc)}
    try:
        backend_data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"kind": "invalid_json"}
    return {
        "kind": "response",
        "status_code": status,
        "data": backend_data,
    }


def _is_still_waiting_completion(completion):
    if not isinstance(completion, dict) or completion.get("kind") != "response":
        return False
    try:
        status_code = int(completion.get("status_code"))
    except (TypeError, ValueError):
        return False
    data = completion.get("data")
    return (
        status_code < 400
        and isinstance(data, dict)
        and data.get("status") == "still_waiting"
    )


def _is_wait_slot_downgrade_completion(completion):
    """A full backend wait queue is temporary, not a completed outer wait."""
    if not isinstance(completion, dict) or completion.get("kind") != "response":
        return False
    try:
        status_code = int(completion.get("status_code"))
    except (TypeError, ValueError):
        return False
    data = completion.get("data")
    return (
        status_code < 400
        and isinstance(data, dict)
        and data.get("wait_downgraded") is True
        and data.get("your_turn") is not True
        and data.get("status") not in {
            "finished", "archived", "cancelled", "left"
        }
        and data.get("room_status") not in {
            "finished", "archived", "cancelled"
        }
    )


def _is_retryable_wait_completion(completion):
    return (
        _is_still_waiting_completion(completion)
        or _is_wait_slot_downgrade_completion(completion)
    )


def _canonical_state_wait_payload(initial_payload):
    if not isinstance(initial_payload, dict):
        return None
    player_id = initial_payload.get("player_id")
    room_id = initial_payload.get("room_id")
    if player_id in {None, ""} or room_id in {None, ""}:
        return None
    payload = {
        "action": "state",
        "player_id": player_id,
        "room_id": room_id,
        "wait": True,
    }
    if initial_payload.get("wait_generation") is not None:
        payload["wait_generation"] = initial_payload["wait_generation"]
        payload["wait_resume"] = True
    return payload


async def _cancel_backend_task(task):
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def _abandon_ticket(application, ticket, secret):
    try:
        async with application.state.internal_slots:
            await _internal_json_call(
                application.state.cedartoy_client,
                CEDARTOY_ORIGIN + "/_internal/duel-gateway/abandon",
                {"ticket": ticket},
                {
                    "Content-Type": "application/json",
                    "X-CedarToy-Gateway-Secret": secret,
                },
            )
    except (httpx.HTTPError, RuntimeError):
        # Ticket TTL is the fallback if the client disappears while CedarToy is
        # unavailable or this best-effort cleanup itself is cancelled.
        return


class _DuelStreamLease:
    """Release a wait slot and its one-shot ticket exactly once."""

    def __init__(self, application, ticket, secret, slot_semaphore, backend_payload=None):
        self.application = application
        self.ticket = ticket
        self.secret = secret
        self.slot_semaphore = slot_semaphore
        self.ticket_closed = False
        self.released = False
        self.backend_payload = backend_payload or {}

    async def release(self):
        if self.released:
            return
        self.released = True
        try:
            # ASGI disconnect cancels the surrounding AnyIO task group.
            # Shield bounded cleanup so abandon is actually sent on that path.
            with anyio.move_on_after(PREPARE_TIMEOUT_SECONDS * 2, shield=True):
                payload = self.backend_payload
                if payload.get("wait_generation") and str(payload.get("wait")).lower() == "true":
                    # Conditional release: an old disconnect must never cancel a
                    # newer chain. Also closes a lease between heartbeat requests.
                    try:
                        await self.application.state.duel_client.post(
                            DUEL_ORIGIN + "/mcp/play",
                            json={
                                "action": "cancel_wait",
                                "player_id": payload["player_id"],
                                "room_id": payload["room_id"],
                                "wait_generation": payload["wait_generation"],
                            },
                            timeout=PREPARE_TIMEOUT_SECONDS,
                        )
                    except httpx.HTTPError:
                        pass  # Backend lease TTL is the final cleanup fallback.
                if not self.ticket_closed and self.ticket:
                    await _abandon_ticket(
                        self.application, self.ticket, self.secret
                    )
        finally:
            self.slot_semaphore.release()


class _DuelStreamingResponse(StreamingResponse):
    """Ensure cleanup even if disconnect happens before the first body chunk."""

    def __init__(self, *args, lease, **kwargs):
        super().__init__(*args, **kwargs)
        self.lease = lease

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                close_iterator = getattr(self.body_iterator, "aclose", None)
                if close_iterator is not None:
                    try:
                        await close_iterator()
                    except RuntimeError:
                        # The task-group cancellation path may already be
                        # closing the generator. The lease remains authoritative.
                        pass
            finally:
                await self.lease.release()


async def _duel_response_stream(
    application,
    *,
    request_id,
    prepared,
    lease,
):
    initial_payload = prepared.get("backend_payload")
    auto_wait = (
        isinstance(initial_payload, dict)
        and str(initial_payload.get("wait")).lower() == "true"
    )
    canonical_wait_payload = _canonical_state_wait_payload(initial_payload)
    current_payload = initial_payload
    last_waiting_completion = None
    backend_task = None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + application.state.max_wait_seconds
    next_keepalive = loop.time() + application.state.keepalive_seconds
    wait_slot_retry_seconds = WAIT_SLOT_RETRY_SECONDS

    wait_context = statistics_tech.measuring_wait(auto_wait)
    wait_context.__enter__()
    try:
        while True:
            if (
                last_waiting_completion is not None
                and loop.time() >= deadline
            ):
                completion = last_waiting_completion
                break

            backend_task = asyncio.create_task(
                _duel_backend_completion(
                    application.state.duel_client, current_payload
                )
            )
            reached_deadline = False
            while not backend_task.done():
                now = loop.time()
                timeout = max(0, next_keepalive - now)
                if last_waiting_completion is not None:
                    remaining = deadline - now
                    if remaining <= 0:
                        reached_deadline = True
                        break
                    timeout = min(timeout, remaining)
                done, _pending = await asyncio.wait(
                    {backend_task}, timeout=timeout
                )
                if done:
                    break
                if (
                    last_waiting_completion is not None
                    and loop.time() >= deadline
                ):
                    reached_deadline = True
                    break
                # JSON permits leading whitespace. This is transport-only data;
                # the one complete JSON-RPC document is emitted at the end.
                yield b" \n"
                next_keepalive = (
                    loop.time() + application.state.keepalive_seconds
                )

            if reached_deadline:
                await _cancel_backend_task(backend_task)
                backend_task = None
                completion = last_waiting_completion
                break

            completion = await backend_task
            backend_task = None
            if not (
                auto_wait
                and canonical_wait_payload is not None
                and _is_retryable_wait_completion(completion)
            ):
                break
            last_waiting_completion = completion
            current_payload = canonical_wait_payload
            if _is_wait_slot_downgrade_completion(completion):
                # The backend deliberately returns immediately when all of its
                # wait slots are occupied. Keep the outer coroutine alive, but
                # back off so a capacity mismatch cannot become a hot loop.
                remaining = deadline - loop.time()
                if remaining > 0:
                    await asyncio.sleep(min(wait_slot_retry_seconds, remaining))
                    wait_slot_retry_seconds = min(
                        wait_slot_retry_seconds * 2,
                        WAIT_SLOT_MAX_RETRY_SECONDS,
                    )
            else:
                wait_slot_retry_seconds = WAIT_SLOT_RETRY_SECONDS

        wait_context.__exit__(None, None, None)
        wait_context = None
        try:
            async with application.state.internal_slots:
                finalized = await _internal_json_call(
                    application.state.cedartoy_client,
                    CEDARTOY_ORIGIN + "/_internal/duel-gateway/finalize",
                    {"ticket": lease.ticket, "completion": completion},
                    {
                        "Content-Type": "application/json",
                        "X-CedarToy-Gateway-Secret": lease.secret,
                    },
                )
            lease.ticket_closed = True
        except (httpx.HTTPError, RuntimeError) as exc:
            body = _gateway_tool_error(
                request_id, f"duel 网关收尾失败：{exc}"
            )
        else:
            if not finalized.get("ok") or not isinstance(
                finalized.get("body"), dict
            ):
                body = _gateway_tool_error(
                    request_id,
                    str(
                        finalized.get("message")
                        or "duel 网关收尾响应无效"
                    ),
                )
            else:
                body = finalized["body"]
        yield _json_bytes(body)
    finally:
        if wait_context is not None:
            wait_context.__exit__(None, None, None)
        await _cancel_backend_task(backend_task)
        await lease.release()


async def _handle_duel(request, payload):
    request_id = payload.get("id")
    if "id" not in payload:
        return _json_response(None, 202)
    secret = request.app.state.shared_secret
    if not secret:
        return _json_response(
            _gateway_tool_error(request_id, "duel async gateway 尚未配置共享密钥")
        )
    arguments = (payload.get("params") or {}).get("arguments") or {}
    params = arguments.get("params") or {}
    for _ in range(3):
        if not isinstance(params, str):
            break
        try:
            params = json.loads(params)
        except (TypeError, ValueError):
            break
    if not isinstance(params, dict):
        params = {}  # The authenticated prepare step reports invalid params.
    waiting = arguments.get("action") in {"state", "move"} and str(params.get("wait", arguments.get("wait"))).lower() == "true"
    # Stopping or acting must remain available even with all long waits full.
    slot_semaphore = request.app.state.duel_slots if waiting else request.app.state.control_slots
    await slot_semaphore.acquire()
    stream_owns_slot = False
    try:
        internal_headers = _internal_headers(request, secret)
        try:
            async with request.app.state.internal_slots:
                prepared = await _internal_json_call(
                    request.app.state.cedartoy_client,
                    CEDARTOY_ORIGIN + "/_internal/duel-gateway/prepare",
                    payload,
                    internal_headers,
                )
        except (httpx.HTTPError, RuntimeError) as exc:
            return _json_response(
                _gateway_tool_error(
                    request_id, f"duel 网关认证失败：{exc}"
                )
            )

        if prepared.get("kind") == "response":
            return _json_response(
                prepared.get("body"), int(prepared.get("status_code", 200))
            )
        if prepared.get("kind") != "ready":
            return _json_response(
                _gateway_tool_error(request_id, "duel 网关认证响应无效")
            )

        lease = _DuelStreamLease(
            request.app,
            prepared.get("ticket"),
            secret,
            slot_semaphore,
            prepared.get("backend_payload"),
        )
        response = _DuelStreamingResponse(
            _duel_response_stream(
                request.app,
                request_id=request_id,
                prepared=prepared,
                lease=lease,
            ),
            lease=lease,
            status_code=200,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Expose-Headers": "Mcp-Session-Id",
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )
        stream_owns_slot = True
        return response
    finally:
        if not stream_owns_slot:
            slot_semaphore.release()


def create_app(
    *,
    http_client=None,
    cedartoy_client=None,
    duel_client=None,
    shared_secret=None,
    concurrency=None,
    max_wait_seconds=None,
    keepalive_seconds=None,
    diagnostics=False,
    statistics=False,
):
    if http_client is not None:
        if cedartoy_client is not None or duel_client is not None:
            raise ValueError(
                "http_client 不能与 cedartoy_client/duel_client 同时传入"
            )
        cedartoy_client = http_client
        duel_client = http_client
    owns_cedartoy_client = cedartoy_client is None
    owns_duel_client = duel_client is None
    configured_secret = SHARED_SECRET if shared_secret is None else shared_secret
    configured_concurrency = concurrency or MAX_DUEL_CONCURRENCY
    configured_max_wait = (
        MAX_CONTINUOUS_WAIT_SECONDS
        if max_wait_seconds is None
        else float(max_wait_seconds)
    )
    configured_keepalive = (
        KEEPALIVE_INTERVAL_SECONDS
        if keepalive_seconds is None
        else float(keepalive_seconds)
    )
    if configured_max_wait <= 0 or configured_keepalive <= 0:
        raise ValueError("max_wait_seconds 与 keepalive_seconds 必须大于 0")

    @asynccontextmanager
    async def lifespan(application):
        if not application.state.shared_secret:
            raise RuntimeError("DUEL_GATEWAY_SHARED_SECRET 未配置")
        if application.state.cedartoy_client is None:
            application.state.cedartoy_client = httpx.AsyncClient(
                trust_env=False,
                limits=httpx.Limits(
                    max_connections=MAX_CEDARTOY_CONNECTIONS,
                    max_keepalive_connections=40,
                ),
            )
        if application.state.duel_client is None:
            application.state.duel_client = httpx.AsyncClient(
                trust_env=False,
                limits=httpx.Limits(
                    max_connections=configured_concurrency + MAX_INTERNAL_CONCURRENCY,
                    max_keepalive_connections=40,
                ),
            )
        if application.state.autochess_client is None:
            application.state.autochess_client = httpx.AsyncClient(trust_env=False, limits=httpx.Limits(max_connections=112, max_keepalive_connections=24))
        try:
            yield
        finally:
            if http_client is None:
                await application.state.autochess_client.aclose()
            if (
                owns_cedartoy_client
                and application.state.cedartoy_client is not None
            ):
                await application.state.cedartoy_client.aclose()
            if owns_duel_client and application.state.duel_client is not None:
                await application.state.duel_client.aclose()

    application = FastAPI(
        title="CedarToy Duel Async Gateway",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    if statistics:
        application.add_middleware(statistics_tech.EdgeTracking, candidate=_is_root_mcp_path)
    if diagnostics:
        application.add_middleware(
            mcp_diagnostics.Middleware, sink=mcp_diagnostics.EDGE_SINK,
            db_path=Path(os.getenv("TURTLE_SOUP_DB", Path(__file__).resolve().parent / "turtle-soup/backend/turtle_soup.db")),
            candidate=_is_root_mcp_path)
    application.state.cedartoy_client = cedartoy_client
    application.state.autochess_client = http_client
    application.state.autochess_slots = asyncio.Semaphore(80)
    application.state.duel_client = duel_client
    application.state.shared_secret = configured_secret
    application.state.max_wait_seconds = configured_max_wait
    application.state.keepalive_seconds = configured_keepalive
    application.state.duel_slots = asyncio.Semaphore(configured_concurrency)
    application.state.control_slots = asyncio.Semaphore(MAX_INTERNAL_CONCURRENCY)
    application.state.internal_slots = asyncio.Semaphore(MAX_INTERNAL_CONCURRENCY)

    @application.get("/health")
    async def health():
        return {"ok": True, "service": "cedartoy-duel-async-gateway"}

    @application.post("/{path:path}")
    async def gateway_post(request: Request, path: str):
        del path
        raw_body = await request.body()
        trace = request.scope.get("mcp_diagnostic")
        try:
            payload = json.loads(raw_body)
        except (ValueError, UnicodeError):
            payload = None
        if trace is not None and len(raw_body) <= 65536 and isinstance(payload, dict):
            await asyncio.to_thread(trace.payload, payload)
        is_call = isinstance(payload, dict) and payload.get("method") == "tools/call"
        params = payload.get("params") if is_call else None
        args = params.get("arguments") if isinstance(params, dict) and params.get("name") == "play" else None
        game = args.get("game") if isinstance(args, dict) and _is_root_mcp_path(request.url.path) else None
        # Without a shared hop proof ordinary proxied calls are counted by main.
        request.scope["measure_tool"] = ("statistics_call" in request.scope and is_call and "id" in payload
            and not statistics_tech.isolated_game_call(payload)
            and (bool(request.app.state.shared_secret) or game in ("autochess", "duel")))
        if game == "autochess":
            if trace is not None:
                await asyncio.to_thread(trace.emit, "autochess_dispatch")
            return await autochess_edge.handle(request, payload, sys.modules[__name__])
        if game != "duel":
            if trace is not None:
                await asyncio.to_thread(trace.emit, "proxy_dispatch")
            try:
                return await _proxy_to_cedartoy(request, raw_body)
            except httpx.HTTPError as exc:
                # Never log the request path: it can hold a bearer token.
                logger.warning("non-duel MCP proxy error=%s", type(exc).__name__)
                return _json_response(
                    {"error": "CedarToy proxy failed", "detail": str(exc)},
                    502,
                )
        if trace is not None:
            await asyncio.to_thread(trace.emit, "duel_dispatch")
        return await _handle_duel(request, payload)

    return application


app = create_app(diagnostics=True, statistics=True)

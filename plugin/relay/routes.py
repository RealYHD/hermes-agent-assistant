"""The in-process relay router: a Starlette/FastAPI ``APIRouter`` that replaces
the standalone ``:8767`` aiohttp application's route table (Option A).

Mounted by the webapp host under the plugin prefix (``/api/plugins/hermes-relay``),
it serves:

* Every HTTP route ``create_app`` registered — pairing, sessions, usage, media,
  clipboard, voice *config*, bridge/desktop, notifications, phone, profiles,
  relay info/security — with each endpoint calling :class:`~plugin.relay.core.RelayCore`
  **directly in-process** (no ``httpx`` hop). The proven ``server.py`` handlers
  are reused as-is through a small compatibility adapter that presents them the
  aiohttp-shaped ``request`` surface they expect (``app``/``query``/``headers``/
  ``match_info``/``remote``/``json()``/``multipart()``/``body_exists``) and
  translates their aiohttp ``Response``/``HTTPException`` returns into Starlette
  responses (including ``FileResponse``).
* ``/transport/ws`` (+ legacy ``/ws`` and ``/`` aliases): the port of
  ``handle_ws`` / ``_authenticate`` / ``_on_message`` / ``_on_disconnect`` onto
  a Starlette WebSocket, with the spike constraints applied:

  - **Size limit**: the host's ``ws_max_size`` is a global 384 MiB and Starlette
    has no per-route equivalent of aiohttp's ``max_msg_size``, so the app
    enforces its own per-message cap (``_WS_MAX_BYTES`` = the dashboard
    transport's ``_TRANSPORT_WS_LIMIT``, 4 MiB) and closes ``1009``.
  - **No per-route heartbeat**: the host owns ping globally; nothing here
    configures or depends on a ping loop.
  - **Peer/proto**: taken from the Starlette scope (``proxy_headers`` is off in
    production, so the scope peer is the real one). Client-supplied forwarding
    headers (``X-Forwarded-*``) are never read for peer, proto or rate-limit
    decisions; the only overrides are the secret-validated Secure Link and
    Dashboard ingress hops, exactly as ``handle_ws`` trusted them.
  - **Device declaration**: a successful ``system/auth`` payload may carry a
    ``device`` block, which is validated and declared through
    :func:`plugin.relay.device_bridge.declare`; a later
    ``system/capabilities`` envelope re-declares or withdraws it. Chat
    envelopes that name a ``session_id`` note the declaring connection on that
    session (``device_bridge.note_connection``), which also binds the session's
    tool task key so ``device="user"`` dispatch resolves. ``device.response``
    frames settle pinned ``device.*`` requests via
    :mod:`plugin.relay.device_channel`.

Connection drain: each socket runs a small watcher that closes it (``1008``)
once the plugin reports disabled — the host has no plugin lifespan hook — and
``RelayCore.shutdown()`` (supervisor task cancellation, channel close, client
close) is what the plugin-disable path must await; uvicorn will not cancel
router-started tasks for us.

Voice *WebSocket* upgrade routes
(``/voice/output/{session_id}``, ``/voice/realtime/{session_id}``,
``/voice/realtime-agent/{session_id}``) are fully ported: pre-upgrade checks
run against the scope-derived :class:`_VoiceWsRequest`, the socket is
accepted, and the aiohttp voice loops run over the aiohttp-shaped
:class:`~plugin.relay.realtime_voice.StarletteVoiceSocket` (app-side 2 MiB
per-message cap, no per-route heartbeat — the host owns ping globally; see
the voice section below). Voice HTTP/config routes work normally.

Temporary compatibility seam (deliberate, four-file constraint): the HTTP
endpoints call the *existing* ``server.py`` aiohttp handlers in-process through
``_CompatRequest`` rather than rewritten copies of their ~4k lines of logic —
that is the "no httpx, call RelayCore directly" hop removed, but the handlers
themselves still live in ``server.py``. The wave that owns ``server.py`` ports
them out and this adapter shrinks with it; :func:`create_router` is the
stable surface either way (proven 1:1 against ``create_app`` by a parity check:
96 HTTP method+path pairs, 5 WS-upgrade paths, no extras or dupes).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import sys
from typing import Any, Awaitable, Callable, Iterable, Optional

from aiohttp import web
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    PlainTextResponse,
    Response,
)
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import device_bridge, device_channel
from .auth import parse_supervised_mode
from .core import get_core
from .server import (
    _build_auth_ok_payload,
    _extract_client_capabilities,
    _handle_system,
    _on_disconnect,
    _route_credential_for_auth,
    _send_system,
    _track_task,
    handle_bridge_activity,
    handle_bridge_apps_legacy,
    handle_bridge_broadcast,
    handle_bridge_call,
    handle_bridge_clipboard,
    handle_bridge_current_app,
    handle_bridge_describe_node,
    handle_bridge_devices,
    handle_bridge_diff_screen,
    handle_bridge_drag,
    handle_bridge_events_recent,
    handle_bridge_events_stream,
    handle_bridge_find_nodes,
    handle_bridge_get_apps,
    handle_bridge_location,
    handle_bridge_long_press,
    handle_bridge_media,
    handle_bridge_open_app,
    handle_bridge_ping,
    handle_bridge_press_key,
    handle_bridge_return_to_hermes,
    handle_bridge_screenshot,
    handle_bridge_scroll,
    handle_bridge_screen,
    handle_bridge_screen_hash,
    handle_bridge_search_contacts,
    handle_bridge_select_active,
    handle_bridge_send_intent,
    handle_bridge_send_mms,
    handle_bridge_send_sms,
    handle_bridge_setup,
    handle_bridge_share_media,
    handle_bridge_status,
    handle_bridge_swipe,
    handle_bridge_tap,
    handle_bridge_tap_text,
    handle_bridge_type,
    handle_bridge_wait,
    handle_clipboard_inbox,
    handle_context_injected,
    handle_desktop_dispatch,
    handle_desktop_health,
    handle_desktop_ping,
    handle_health,
    handle_image_activity,
    handle_media_by_path,
    handle_media_get,
    handle_media_inspect,
    handle_media_mark_sensitive,
    handle_media_register,
    handle_media_upload,
    handle_model_capabilities,
    handle_notifications_recent,
    handle_pairing_approve,
    handle_pairing_mint,
    handle_pairing_register,
    handle_phone_message,
    handle_phone_outbound,
    handle_phone_replies,
    handle_phone_threads,
    handle_profile_avatar,
    handle_profile_config,
    handle_profile_memory,
    handle_profile_memory_put,
    handle_profile_skills,
    handle_profile_soul,
    handle_profile_soul_put,
    handle_provider_usage,
    handle_relay_info,
    handle_relay_security_get,
    handle_relay_security_patch,
    handle_relay_update_check,
    handle_secure_link_preflight,
    handle_sessions_extend,
    handle_sessions_list,
    handle_sessions_revoke,
)

try:  # The host runs FastAPI; a bare Starlette install gets a thin shim.
    from fastapi import APIRouter
except ImportError:  # pragma: no cover - environment without FastAPI
    from starlette.routing import Router as _StarletteRouter

    class APIRouter(_StarletteRouter):  # type: ignore[no-redef,misc]
        def add_api_route(
            self,
            path: str,
            endpoint: Callable[..., Awaitable[Response]],
            *,
            methods: Optional[Iterable[str]] = None,
            **_kwargs: Any,
        ) -> None:
            self.add_route(path, endpoint, methods=list(methods or ["GET"]))

        def add_api_websocket_route(self, path: str, endpoint: Any) -> None:
            self.add_websocket_route(path, endpoint)

        def websocket(self, path: str) -> Callable[..., Any]:
            def decorator(endpoint: Callable[..., Any]) -> Callable[..., Any]:
                self.add_websocket_route(path, endpoint)
                return endpoint

            return decorator


logger = logging.getLogger("hermes_relay.routes")

# App-side WebSocket message cap. The host's ws_max_size is a global 384 MiB
# with no Starlette per-route equivalent, so we enforce the dashboard
# transport's limit ourselves and close 1009 on breach.
_WS_MAX_BYTES = 4 * 1024 * 1024
# aiohttp's ``client_max_size`` for JSON bodies (``create_app`` used 2 MiB so
# the handlers' own 1 MB content gate is the real gate).
_HTTP_BODY_LIMIT = 2 * 1024 * 1024

_LOOPBACK = ("127.0.0.1", "::1")
_DASHBOARD_PROXY_SECRET_HEADER = "X-Hermes-Dashboard-Proxy-Secret"
_PROXY_PEER_HEADER = "X-Hermes-Proxy-Peer"
_PROXY_PROTO_HEADER = "X-Hermes-Proxy-Proto"
_SECURE_PROXY_SECRET_HEADER = "X-Hermes-Proxy-Secret"
_DASHBOARD_PROXY_CONTEXT = b"hermes-relay/dashboard-ingress/v1"

_AUTH_TIMEOUT_S = 30.0


# ── Peer / proto resolution ─────────────────────────────────────────────


def _dashboard_proxy_secret() -> str:
    """Purpose-separated credential for the Dashboard's loopback ingress —
    derived from the relay's private host secret, never client-supplied."""
    configured = os.environ.get("HERMES_RELAY_DASHBOARD_PROXY_SECRET", "").strip()
    if configured:
        return hashlib.sha256(_DASHBOARD_PROXY_CONTEXT + configured.encode()).hexdigest()
    from .qr_sign import load_or_create_secret

    return hmac.new(load_or_create_secret(), _DASHBOARD_PROXY_CONTEXT, hashlib.sha256).hexdigest()


def _resolve_peer(websocket: WebSocket, core: Any) -> tuple[str, Optional[str]]:
    """``(peer, outer_proto_override)`` for one accepted socket.

    The scope peer is authoritative (``proxy_headers`` off in production; in
    gated mode whatever the host resolved — never an ``X-Forwarded-*`` value we
    read ourselves). Overrides require the matching HMAC/secret, exactly like
    ``handle_ws`` / ``_trusted_dashboard_ingress`` trusted them, and the
    Dashboard check is judged on the raw socket peer (as upstream did).
    """
    socket_peer = websocket.client.host if websocket.client else "unknown"
    peer = socket_peer
    outer_proto: Optional[str] = None
    if socket_peer in _LOOPBACK:
        # Secure Link's private hop: a secret only this process knows.
        supplied = websocket.headers.get(_SECURE_PROXY_SECRET_HEADER, "")
        if supplied and secrets.compare_digest(supplied, core.secure_proxy_internal_secret):
            forwarded = websocket.headers.get(_PROXY_PEER_HEADER, "").strip()
            peer = forwarded or socket_peer
        # Dashboard ingress: purpose-separated HMAC, peer validated as an IP.
        supplied = websocket.headers.get(_DASHBOARD_PROXY_SECRET_HEADER, "")
        if supplied and secrets.compare_digest(supplied, _dashboard_proxy_secret()):
            forwarded = websocket.headers.get(_PROXY_PEER_HEADER, "").strip()
            try:
                peer = str(ipaddress.ip_address(forwarded))
            except ValueError:
                peer = socket_peer
            proto = websocket.headers.get(_PROXY_PROTO_HEADER, "").strip().lower()
            if proto in {"ws", "wss"}:
                outer_proto = proto
    return peer, outer_proto


def _transport_hint(websocket: WebSocket, outer_proto: Optional[str]) -> str:
    """Port of ``_detect_transport_hint`` for the Starlette scope: the trusted
    outer proto wins, else the scope's own scheme (no ssl_object sniffing
    exists here), else ``unknown``."""
    if outer_proto in {"ws", "wss"}:
        return outer_proto
    scheme = (websocket.url.scheme or "").lower()
    if scheme in {"https", "wss"}:
        return "wss"
    if scheme in {"http", "ws"}:
        return "ws"
    return "unknown"


# ── The relay connection adapter ────────────────────────────────────────


class _RelayConnection:
    """One accepted relay WebSocket, exposing the aiohttp surface the channel
    handlers, reused ``server.py`` helpers and the device bridge expect:
    ``closed``, ``close_code``, ``send_str``/``send_json``, ``close(code,
    message)``, a ``user_device`` slot written by ``device_bridge.declare``,
    and the thread-safe ``post_frame`` the device channel writes through."""

    def __init__(self, websocket: WebSocket, *, max_msg_size: int = _WS_MAX_BYTES) -> None:
        self._ws = websocket
        self._loop = asyncio.get_running_loop()
        self._closed = False
        self._close_code: Optional[int] = None
        self.max_msg_size = max_msg_size
        #: The declared device descriptor (native ``declare`` records it here).
        self.user_device: Optional[dict[str, Any]] = None

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def close_code(self) -> Optional[int]:
        return self._close_code

    async def receive_text(self) -> Optional[str]:
        """The next TEXT frame; ``None`` on disconnect/close. Oversized
        messages close the socket with ``1009`` (app-side limit, see module
        docstring); binary frames are not part of the relay protocol and are
        skipped, mirroring the aiohttp loop's TEXT-only handling."""
        while True:
            try:
                message = await self._ws.receive()
            except (RuntimeError, WebSocketDisconnect):  # pragma: no cover - post-close race
                return None
            kind = message.get("type")
            if kind == "websocket.receive":
                text = message.get("text")
                if text is not None:
                    if len(text.encode("utf-8")) > self.max_msg_size:
                        logger.warning(
                            "WebSocket message over %d bytes — closing 1009",
                            self.max_msg_size,
                        )
                        await self.close(code=1009, message=b"message too large")
                        return None
                    return text
                data = message.get("bytes")
                if data is not None:
                    if len(data) > self.max_msg_size:
                        await self.close(code=1009, message=b"message too large")
                        return None
                    continue
                continue
            if kind in ("websocket.disconnect", "websocket.close", "websocket.error"):
                return None
            # Any other message type: ignore and keep reading.

    async def send_str(self, text: str) -> None:
        if self._closed:
            raise ConnectionResetError("relay connection is closed")
        await self._ws.send_text(text)

    async def send_json(self, data: Any) -> None:
        await self.send_str(json.dumps(data))

    async def close(self, code: int = 1000, message: Any = None) -> None:
        if self._closed:
            return
        self._closed = True
        self._close_code = code or 1000
        if isinstance(message, (bytes, bytearray)):
            reason = bytes(message).decode("utf-8", "replace")
        else:
            reason = str(message or "")
        # RFC 6455 reason is capped at 123 UTF-8 bytes.
        reason = reason.encode("utf-8")[:123].decode("utf-8", "replace")
        try:
            await self._ws.close(code=self._close_code, reason=reason or None)
        except Exception:  # noqa: BLE001 — already gone
            logger.debug("websocket close failed", exc_info=True)

    def post_frame(self, frame: dict) -> Any:
        """Schedule ``frame`` on this connection's event loop — callable from
        the tool/gateway worker threads the device channel blocks on. Returns
        the future to attach ``add_done_callback`` to, or raises
        ``ConnectionError`` when the socket cannot take the frame."""
        if self._closed:
            raise ConnectionResetError("relay connection is closed")
        if self._loop.is_closed():
            raise ConnectionError("relay event loop is closed")
        data = json.dumps(frame)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            return self._loop.create_task(self._write(data))
        return asyncio.run_coroutine_threadsafe(self._write(data), self._loop)

    async def _write(self, data: str) -> None:
        if self._closed:
            raise ConnectionResetError("relay connection is closed")
        await self._ws.send_text(data)


# ── HTTP compatibility layer ────────────────────────────────────────────


class _CompatRequest:
    """The aiohttp ``web.Request`` surface the existing handlers use, backed by
    a Starlette request and the :class:`RelayCore` instance. Peer is the raw
    scope client (loopback branches keep their meaning); JSON bodies honour the
    old 2 MiB ``client_max_size`` (multipart streams past it exactly as aiohttp
    did, carrying only the handler-side limits); multipart is parsed through
    Starlette's form reader behind an aiohttp-shaped reader (``next()`` /
    ``async for`` / ``read_chunk``)."""

    def __init__(self, request: Request, core: Any) -> None:
        self._request = request
        self._core = core
        self.app = {"server": core}
        self.match_info: dict[str, str] = dict(request.path_params)
        self.headers = request.headers
        self.query = request.query_params
        client = request.client
        self.remote: Optional[str] = client.host if client else None
        self.scheme = request.url.scheme
        self.transport = None  # no raw socket handle; voice_auth reads it defensively
        self.method = request.method
        self._body: Optional[bytes] = None

    @classmethod
    async def create(cls, request: Request, core: Any) -> "_CompatRequest":
        """Build the adapter, eagerly reading (and size-checking) a non-multipart
        body so the synchronous ``body_exists`` / ``can_read_body`` properties
        match aiohttp's semantics. Multipart skips this: Starlette's form parser
        reads it on demand under :meth:`multipart`'s own ceiling."""
        self = cls(request, core)
        if not self.content_type.startswith("multipart/"):
            declared = self._content_length()
            if declared is not None and declared > _HTTP_BODY_LIMIT:
                raise web.HTTPRequestEntityTooLarge(_HTTP_BODY_LIMIT, declared)
            raw = await request.body()
            if len(raw) > _HTTP_BODY_LIMIT:
                raise web.HTTPRequestEntityTooLarge(_HTTP_BODY_LIMIT, len(raw))
            self._body = bytes(raw)
        return self

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type") or ""

    @property
    def body_exists(self) -> bool:
        return bool(self._body or b"")

    @property
    def can_read_body(self) -> bool:
        return bool(self._body or b"")

    def _content_length(self) -> Optional[int]:
        raw = self.headers.get("content-length", "")
        if raw and raw.isdigit():
            return int(raw)
        return None

    async def body(self) -> bytes:
        if self._body is None:
            declared = self._content_length()
            if declared is not None and declared > _HTTP_BODY_LIMIT:
                raise web.HTTPRequestEntityTooLarge(_HTTP_BODY_LIMIT, declared)
            raw = await self._request.body()
            if len(raw) > _HTTP_BODY_LIMIT:
                raise web.HTTPRequestEntityTooLarge(_HTTP_BODY_LIMIT, len(raw))
            self._body = bytes(raw)
        return self._body

    async def read(self) -> bytes:
        return await self.body()

    async def json(self) -> Any:
        raw = await self.body()
        return json.loads(raw.decode("utf-8"))

    async def multipart(self) -> "_CompatMultipartReader":
        declared = self._content_length()
        ceiling = int(getattr(self._core.media, "max_size_bytes", 100 * 1024 * 1024)) + 16 * 1024 * 1024
        if declared is not None and declared > ceiling:
            raise web.HTTPRequestEntityTooLarge(ceiling, declared)
        try:
            form = await self._request.form()
        except Exception as exc:  # noqa: BLE001 — parser raises varied types
            raise ValueError(f"malformed multipart body: {exc}") from exc
        return _CompatMultipartReader([_CompatPart(name, value) for name, value in form.multi_items()])


class _CompatPart:
    """One multipart field with aiohttp ``BodyPartReader``'s reading surface."""

    __slots__ = ("name", "filename", "headers", "_upload")

    def __init__(self, name: str, value: Any) -> None:
        self.name = name
        if hasattr(value, "read"):  # starlette UploadFile
            self._upload = value
            self.filename = getattr(value, "filename", None)
            self.headers = value.headers
        else:
            self._upload = None
            self.filename = None
            self.headers = {}

    async def read_chunk(self, size: int = 64 * 1024) -> bytes:
        if self._upload is None:
            return b""
        data = await self._upload.read(size)
        return data or b""


class _CompatMultipartReader:
    def __init__(self, parts: list[_CompatPart]) -> None:
        self._parts = parts

    async def next(self) -> Optional[_CompatPart]:
        return self._parts.pop(0) if self._parts else None

    def __aiter__(self) -> "_CompatMultipartReader":
        return self

    async def __anext__(self) -> _CompatPart:
        part = await self.next()
        if part is None:
            raise StopAsyncIteration
        return part


def _translate_response(result: Any) -> Response:
    """aiohttp ``Response`` / ``HTTPException`` / ``FileResponse`` → Starlette."""
    if isinstance(result, Response):
        return result
    if result is None:
        return Response()
    status = int(getattr(result, "status", 200) or 200)
    headers = {
        name: value
        for name, value in getattr(result, "headers", {}).items()
        if name.lower() != "content-length"
    }
    if isinstance(result, web.FileResponse):
        path = getattr(result, "_path", None) or getattr(result, "path", None)
        return FileResponse(str(path), status_code=status, headers=headers)
    body = getattr(result, "body", None)
    if body is None:
        content = b""
    elif isinstance(body, (bytes, bytearray)):
        content = bytes(body)
    elif isinstance(body, str):
        content = body.encode("utf-8")
    else:  # pragma: no cover — aiohttp Payload bodies are not produced here
        content = str(body).encode("utf-8")
    return Response(content=content, status_code=status, headers=headers)


def _endpoint(handler: Any) -> Callable[[Request], Awaitable[Response]]:
    """Wrap one ``server.py`` aiohttp handler (module function or dotted path
    resolved on the core per request) as a Starlette endpoint calling
    RelayCore directly."""

    async def endpoint(request: Request) -> Response:
        core = get_core()
        await core.ensure_started()
        target = handler
        if not callable(target):
            target = core
            for part in str(handler).split("."):
                target = getattr(target, part)
        try:
            compat = await _CompatRequest.create(request, core)
            result = await target(compat)
        except web.HTTPException as exc:
            return _translate_response(exc)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — parity with aiohttp's bare 500
            logger.exception("relay route %s %s failed", request.method, request.url.path)
            return PlainTextResponse("Internal Server Error", status_code=500)
        return _translate_response(result)

    endpoint.__name__ = str(getattr(handler, "__name__", handler)).rsplit(".", 1)[-1]
    return endpoint


# ── WebSocket authentication + dispatch (port of server.py) ─────────────


class _AuthFailed(Exception):
    """Raised when WebSocket authentication fails."""


async def _apply_device_declaration(conn: _RelayConnection, payload: Any) -> None:
    """Validate + declare the ``device`` block of an auth/capabilities payload
    (``None``/``mode: "off"`` withdraws). A malformed descriptor is logged and
    skipped — auth itself still succeeds, without a device."""
    if not isinstance(payload, dict) or "device" not in payload:
        return
    try:
        device_bridge.declare(conn, payload.get("device"))
    except (ValueError, TypeError) as exc:  # pydantic ValidationError is a ValueError
        logger.warning("Device declaration rejected: %s", exc)


async def _handle_capabilities(conn: _RelayConnection, envelope: dict) -> None:
    """Post-auth ``system/capabilities``: re-declare or withdraw the device."""
    await _apply_device_declaration(conn, envelope.get("payload"))
    await _send_system(
        conn,
        "capabilities.applied",
        {"device_declared": isinstance(conn.user_device, dict)},
        envelope.get("id"),
    )


async def _complete_auth(
    conn: _RelayConnection,
    core: Any,
    session: Any,
    payload: dict,
    remote_ip: str,
    *,
    via_secure_link: bool,
) -> str:
    """Common success tail for every auth path: rate-limit success, broker
    route credential, device declaration, ``auth.ok``."""
    core.rate_limiter.record_success(remote_ip)
    route_credential = await _route_credential_for_auth(session, core) if via_secure_link else None
    # Declare before auth.ok so the route exists the moment the client can act.
    await _apply_device_declaration(conn, payload)
    await _send_system(conn, "auth.ok", _build_auth_ok_payload(session, core, route_credential))
    return session.token


async def _authenticate(
    conn: _RelayConnection,
    core: Any,
    remote_ip: str,
    websocket: WebSocket,
    *,
    via_secure_link: bool = False,
    outer_proto: Optional[str] = None,
) -> Optional[str]:
    """Wait for an auth message and validate it — the ``server._authenticate``
    port. Returns the session token on success, raises ``_AuthFailed`` on
    failure, or returns ``None`` if the client disconnects."""
    try:
        msg = await asyncio.wait_for(conn.receive_text(), timeout=_AUTH_TIMEOUT_S)
    except asyncio.TimeoutError:
        await _send_system(conn, "auth.fail", {"reason": "Authentication timeout"})
        raise _AuthFailed("timeout")

    if msg is None:
        return None

    try:
        envelope = json.loads(msg)
    except json.JSONDecodeError:
        await _send_system(conn, "auth.fail", {"reason": "Invalid message format"})
        raise _AuthFailed("invalid JSON")

    if not isinstance(envelope, dict) or envelope.get("channel") != "system" or envelope.get("type") != "auth":
        await _send_system(conn, "auth.fail", {"reason": "First message must be system/auth"})
        raise _AuthFailed(
            "expected system/auth, got %s/%s"
            % (
                envelope.get("channel") if isinstance(envelope, dict) else None,
                envelope.get("type") if isinstance(envelope, dict) else None,
            )
        )

    payload = envelope.get("payload", {})
    if not isinstance(payload, dict):
        payload = {}
    core._client_capabilities[conn] = _extract_client_capabilities(payload)
    pairing_code = payload.get("pairing_code", "")
    session_token_attempt = payload.get("session_token", "")
    refresh_token_attempt = str(payload.get("refresh_token", "") or "").strip()
    device_hostname = str(payload.get("device_hostname", "") or "").strip()
    device_name = str(payload.get("device_name") or device_hostname or "Unknown device").strip()
    device_id = payload.get("device_id", "unknown")
    client_surface = str(payload.get("client_surface", "unknown") or "unknown")
    device_form_factor = str(payload.get("device_form_factor", "unknown") or "unknown")
    device_model = str(payload.get("device_model", "unknown") or "unknown").strip()
    device_platform = str(payload.get("device_platform", "unknown") or "unknown").strip()
    supervised_mode = parse_supervised_mode(payload.get("supervised_mode"))
    detected_transport = _transport_hint(websocket, outer_proto)

    # Try session token first (reconnection).
    if session_token_attempt:
        session = core.sessions.get_session(session_token_attempt)
        if session is not None:
            core.sessions.update_session_device_metadata(
                session,
                device_name=(device_name if "device_name" in payload or device_hostname else None),
                device_model=(device_model if "device_model" in payload else None),
                device_platform=(device_platform if "device_platform" in payload else None),
                client_surface=(client_surface if "client_surface" in payload else None),
                device_form_factor=(device_form_factor if "device_form_factor" in payload else None),
                supervised_mode=supervised_mode,
            )
            if (
                not refresh_token_attempt
                and device_id
                and not core.sessions.has_trusted_device(session.device_id)
            ):
                core.sessions.issue_refresh_token_for_session(session)
            return await _complete_auth(
                conn, core, session, payload, remote_ip,
                via_secure_link=via_secure_link,
            )

    # A trusted-device refresh token recovers a lost/rotated short token.
    if refresh_token_attempt:
        session = core.sessions.refresh_session(
            refresh_token_attempt,
            device_name=device_name,
            device_id=device_id,
            transport_hint=detected_transport,
            client_surface=client_surface,
            device_form_factor=device_form_factor,
            device_model=device_model,
            device_platform=device_platform,
            supervised_mode=supervised_mode,
        )
        if session is not None:
            return await _complete_auth(
                conn, core, session, payload, remote_ip,
                via_secure_link=via_secure_link,
            )

    # Try pairing code.
    if pairing_code:
        metadata = core.pairing.consume_code(pairing_code)
        if metadata is not None:
            session = core.sessions.create_session(
                device_name,
                device_id,
                ttl_seconds=metadata.ttl_seconds,
                grants=metadata.grants,
                transport_hint=metadata.transport_hint or detected_transport,
                client_surface=client_surface,
                device_form_factor=device_form_factor,
                device_model=device_model,
                device_platform=device_platform,
                supervised_mode=supervised_mode,
                issue_refresh_token=True,
            )
            return await _complete_auth(
                conn, core, session, payload, remote_ip,
                via_secure_link=via_secure_link,
            )

    # Both failed: record into the right rate-limit buckets (see server.py).
    recorded = False
    if session_token_attempt:
        core.rate_limiter.record_session_failure(remote_ip)
        recorded = True
    if refresh_token_attempt:
        core.rate_limiter.record_session_failure(remote_ip)
        recorded = True
    if pairing_code:
        core.rate_limiter.record_pairing_failure(remote_ip)
        recorded = True
    if not recorded:
        core.rate_limiter.record_session_failure(remote_ip)

    reason = "Invalid pairing code or session token"
    await _send_system(conn, "auth.fail", {"reason": reason})
    raise _AuthFailed(reason)


async def _on_message(conn: _RelayConnection, core: Any, raw: str) -> None:
    """Parse an envelope and route it — the ``server._on_message`` port, plus
    the ``device`` channel and the post-auth ``system/capabilities`` declare."""
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Non-JSON message from client: %s", raw[:200])
        return
    if not isinstance(envelope, dict):
        logger.warning("Non-object message from client")
        return

    channel = envelope.get("channel", "")
    msg_type = envelope.get("type", "")
    msg_id = envelope.get("id", "")
    logger.debug("Received: channel=%s type=%s id=%s", channel, msg_type, msg_id)

    if channel == "device":
        if msg_type == "device.response":
            if not device_channel.resolve_response(conn, envelope):
                logger.debug("device.response dropped (no matching open request)")
        else:
            logger.debug("Unhandled device channel type: %s", msg_type)
        return

    if channel == "system":
        if msg_type == "capabilities":
            await _handle_capabilities(conn, envelope)
        else:
            await _handle_system(conn, core, envelope)
        return

    if channel == "chat":
        # A chat envelope naming its session attaches this connection's declared
        # device to that session (sticky route + tool-task binding).
        payload = envelope.get("payload")
        session_id = payload.get("session_id") if isinstance(payload, dict) else None
        if isinstance(session_id, str) and session_id:
            try:
                device_bridge.note_connection(session_id, conn)
            except Exception:  # noqa: BLE001 — noting must never break chat
                logger.debug("note_connection failed for %s", session_id, exc_info=True)
        task = asyncio.create_task(
            core.chat.handle(conn, envelope, core._client_capabilities.get(conn))
        )
        _track_task(core, conn, task)
        return

    if channel == "terminal":
        token = core._clients.get(conn)
        session = core.sessions.get_session(token) if token else None
        if session is None or session.channel_is_expired("terminal"):
            logger.warning(
                "Rejected terminal message from device=%s: terminal grant expired",
                session.device_id if session is not None else "unknown",
            )
            await _send_system(
                conn, "error",
                {"message": "Terminal grant expired for this device"}, msg_id=msg_id,
            )
            return
        _track_task(core, conn, asyncio.create_task(core.terminal.handle(conn, envelope)))
        return

    if channel == "bridge":
        token = core._clients.get(conn)
        session = core.sessions.get_session(token) if token else None
        if session is not None and session.channel_is_expired("bridge"):
            logger.warning(
                "Rejected bridge message from device=%s: bridge grant expired",
                session.device_id,
            )
            await _send_system(
                conn, "error",
                {"message": "Bridge grant expired for this device"}, msg_id=msg_id,
            )
            return
        _track_task(core, conn, asyncio.create_task(core.bridge.handle(conn, envelope, session=session)))
        return

    if channel == "tui":
        _track_task(core, conn, asyncio.create_task(core.tui.handle(conn, envelope)))
        return

    if channel == "notifications":
        _track_task(core, conn, asyncio.create_task(core.notifications.handle(conn, envelope)))
        return

    if channel == "proactive":
        _track_task(core, conn, asyncio.create_task(core.proactive.handle(conn, envelope)))
        return

    if channel == "desktop":
        token = core._clients.get(conn)
        session = core.sessions.get_session(token) if token else None
        _track_task(core, conn, asyncio.create_task(core.desktop.handle(conn, envelope, session=session)))
        return

    logger.warning("Unknown channel: %s", channel)
    await _send_system(conn, "error", {"message": f"Unknown channel: {channel}"}, msg_id=msg_id)


# ── Plugin-disable drain watcher ────────────────────────────────────────


def _dashboard_plugin_state() -> Optional[bool]:
    """Tri-state plugin gate for the per-connection drain watcher: ``True``
    enabled, ``False`` disabled, ``None`` when the host/plugin surface cannot
    be determined (never close on ``None`` — a bare environment has no
    dashboard to disable us)."""
    module = sys.modules.get("hermes_cli.web_server")
    if module is None:
        return None
    get_plugins = getattr(module, "_get_dashboard_plugins", None)
    if not callable(get_plugins):
        return None
    try:
        plugin = next(
            (item for item in get_plugins() if isinstance(item, dict) and item.get("name") == "hermes-relay"),
            None,
        )
        if not isinstance(plugin, dict):
            return False
        plugins_cmd = __import__("hermes_cli.plugins_cmd", fromlist=["_get_enabled_set"])
        enabled = plugins_cmd._get_enabled_set()
        disabled = plugins_cmd._get_disabled_set()
        source = plugin.get("source")
        if source == "bundled":
            return "hermes-relay" not in disabled
        if source == "user":
            return "hermes-relay" in enabled and "hermes-relay" not in disabled
        return False
    except Exception:  # noqa: BLE001 — indeterminate: keep the connection
        return None


async def _plugin_enabled_watch(conn: _RelayConnection) -> None:
    """Close the socket once the plugin reports disabled. The host has no
    plugin lifespan hook, and uvicorn never cancels router-started tasks — the
    legacy dashboard transport polled the same gate."""
    while True:
        await asyncio.sleep(2)
        if _dashboard_plugin_state() is False:
            logger.info("Relay plugin disabled — draining connection")
            await conn.close(code=1008, message=b"Relay plugin disabled")
            return


async def _reject(websocket: WebSocket, status: int, text: str) -> None:
    """Pre-accept rejection: an HTTP denial response when the server supports
    the extension, else a handshake close."""
    try:
        await websocket.send_denial_response(PlainTextResponse(text, status_code=status))
    except Exception:  # noqa: BLE001 — denial extension unsupported
        try:
            await websocket.close(code=1008, reason="request rejected")
        except Exception:  # noqa: BLE001
            pass


async def transport_ws(websocket: WebSocket) -> None:
    """The relay's main WebSocket (``/transport/ws``, ``/ws``, ``/``).

    Port of ``server.handle_ws``: rate-limit on the resolved peer, accept,
    authenticate the first frame, then route envelopes until disconnect; the
    finally-block drains pinned ``device.*`` requests and runs the shared
    disconnect cleanup.
    """
    core = get_core()
    await core.ensure_started()
    peer, outer_proto = _resolve_peer(websocket, core)
    if core.rate_limiter.is_blocked(peer):
        logger.warning("WebSocket from blocked IP %s — rejecting", peer)
        await _reject(
            websocket, 429, "Too many failed authentication attempts. Try again later."
        )
        return

    await websocket.accept()
    conn = _RelayConnection(websocket)
    watcher = asyncio.create_task(_plugin_enabled_watch(conn), name="plugin-disable-watch")
    logger.info("WebSocket connection from %s — waiting for auth", peer)
    registered = False
    try:
        via_secure_link = peer in _LOOPBACK and secrets.compare_digest(
            websocket.headers.get(_SECURE_PROXY_SECRET_HEADER, ""),
            core.secure_proxy_internal_secret,
        )
        try:
            session_token = await _authenticate(
                conn, core, peer, websocket,
                via_secure_link=via_secure_link, outer_proto=outer_proto,
            )
        except _AuthFailed:
            logger.info("Auth failed")
            core._client_capabilities.pop(conn, None)
            core.chat.detach_ws(conn)
            await conn.close()
            return
        if session_token is None:
            # Client disconnected during auth.
            core._client_capabilities.pop(conn, None)
            core.chat.detach_ws(conn)
            await conn.close()
            return

        core._clients[conn] = session_token
        core._client_tasks[conn] = set()
        registered = True
        logger.info("Client authenticated")

        while True:
            text = await conn.receive_text()
            if text is None:
                break
            await _on_message(conn, core, text)
    except asyncio.CancelledError:
        logger.info("WebSocket handler cancelled for %s", peer)
    finally:
        watcher.cancel()
        device_channel.connection_closed(conn)
        if registered:
            await _on_disconnect(conn, core, peer)
        await conn.close()


# ── Voice WebSocket upgrade routes ────────────────────────────────────────────
#
# Port of ``create_app``'s ``_voice_output_ws`` / ``_voice_realtime_ws`` /
# ``_voice_realtime_agent_ws`` wrappers. Each handler's pre-upgrade checks
# run first (they raise the same aiohttp ``HTTPException``s as before), the
# socket is accepted, and the aiohttp voice loop runs over
# :class:`~plugin.relay.realtime_voice.StarletteVoiceSocket` — one shared
# loop body per route with the aiohttp entry, so audio I/O, turn-taking,
# barge-in/cancel and the Hermes-turn bridge behave identically on both
# surfaces.
#
# Spike constraints: the per-message cap is enforced app-side (2 MiB, the
# aiohttp voice routes' ``max_msg_size`` — the host's ``ws_max_size`` is a
# global 384 MiB); there is no per-route heartbeat (the host owns ping
# globally); and peer/proto come from the Starlette scope —
# :class:`_VoiceWsRequest` never reads ``X-Forwarded-*``, so voice auth's
# loopback branch judges the raw socket peer exactly as aiohttp's
# ``request.remote`` did.


class _VoiceWsRequest:
    """The aiohttp ``request`` surface the voice pre-upgrade checks use
    (``require_voice_auth`` + session lookup), backed by the Starlette
    WebSocket scope.

    ``remote`` is the raw scope client (voice auth's loopback / tailnet
    branches keep their meaning); ``scheme`` is the scope scheme normalised
    back to the ``http``/``https`` aiohttp saw on the upgrade request
    (uvicorn reports ``ws``/``wss`` for the same connection). No
    client-supplied forwarding header is consulted anywhere.
    """

    def __init__(self, websocket: WebSocket, core: Any) -> None:
        self.app = {"server": core}
        self.headers = websocket.headers
        self.query = websocket.query_params
        self.match_info: dict[str, str] = dict(websocket.path_params)
        client = websocket.client
        self.remote: Optional[str] = client.host if client else None
        scheme = (websocket.url.scheme or "").lower()
        self.scheme = "https" if scheme in {"wss", "https"} else "http"
        self.transport = None  # no raw socket handle; voice_auth reads it defensively
        self.method = str(websocket.scope.get("method") or "GET")

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type") or ""

    @property
    def body_exists(self) -> bool:
        return False

    @property
    def can_read_body(self) -> bool:
        return False

    async def body(self) -> bytes:
        return b""

    async def read(self) -> bytes:
        return b""

    async def json(self) -> Any:
        raise web.HTTPBadRequest(text="voice WebSocket upgrades carry no body")


async def _run_voice_ws(websocket: WebSocket, handler_attr: str, route: str) -> None:
    """Accept-and-run body for one voice upgrade route.

    Pre-upgrade failures surface as aiohttp ``HTTPException``s — the same
    404/410/403 ``create_app`` answered with — and become a denial response
    while the handshake is still pending; :func:`_reject` falls back to a
    ``1008`` close if the socket was already accepted (an error thrown from
    inside a running loop).
    """
    core = get_core()
    await core.ensure_started()
    request = _VoiceWsRequest(websocket, core)
    handler = getattr(core, handler_attr)
    try:
        await handler.handle_ws_starlette(websocket, request)
    except web.HTTPException as exc:
        text = str(
            getattr(exc, "text", None)
            or getattr(exc, "reason", None)
            or "request rejected"
        )
        await _reject(websocket, int(exc.status), text)
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — close 1011, the loop logged its context
        logger.exception("voice WebSocket %s failed", route)
        try:
            await websocket.close(code=1011, reason="internal error")
        except Exception:  # noqa: BLE001 — never accepted or already gone
            pass


async def _voice_output_ws(websocket: WebSocket) -> None:
    """``/voice/output/{session_id}`` — the streaming TTS renderer upgrade."""
    await _run_voice_ws(websocket, "voice_output", "/voice/output/{session_id}")


async def _voice_realtime_ws(websocket: WebSocket) -> None:
    """``/voice/realtime/{session_id}`` — the realtime provider playground upgrade."""
    await _run_voice_ws(websocket, "realtime_voice", "/voice/realtime/{session_id}")


async def _voice_realtime_agent_ws(websocket: WebSocket) -> None:
    """``/voice/realtime-agent/{session_id}`` — the voice bridge (E2E provider
    for audio/turn-taking, Hermes backend for reasoning/tool turns) upgrade."""
    await _run_voice_ws(websocket, "realtime_agent", "/voice/realtime-agent/{session_id}")


# ── Route table (mirrors create_app's, same order) ─────────────────────

#: ``(methods, path, handler)`` — handler is a ``server.py`` module function
#: or a dotted attribute path resolved on the core per request (voice handlers
#: live on core instances).
_HTTP_ROUTES: tuple[tuple[list[str], str, Any], ...] = (
    (["GET"], "/health", handle_health),
    (["GET"], "/secure-link/preflight", handle_secure_link_preflight),
    (["POST"], "/pairing/register", handle_pairing_register),
    (["POST"], "/pairing/mint", handle_pairing_mint),
    (["POST"], "/pairing/approve", handle_pairing_approve),
    (["GET"], "/sessions", handle_sessions_list),
    (["DELETE"], "/sessions/{token_prefix}", handle_sessions_revoke),
    (["PATCH"], "/sessions/{token_prefix}", handle_sessions_extend),
    (["GET"], "/usage/providers", handle_provider_usage),
    (["GET"], "/chat/image-activity", handle_image_activity),
    (["GET"], "/desktop/_ping", handle_desktop_ping),
    (["GET"], "/desktop/health", handle_desktop_health),
    (["POST"], "/desktop/{tool_name}", handle_desktop_dispatch),
    (["POST"], "/clipboard/inbox", handle_clipboard_inbox),
    (["POST"], "/media/register", handle_media_register),
    (["POST"], "/media/upload", handle_media_upload),
    (["POST"], "/media/{token}/sensitive", handle_media_mark_sensitive),
    (["GET"], "/media/by-path", handle_media_by_path),
    (["GET"], "/media/{token}", handle_media_get),
    (["POST"], "/voice/transcribe", "voice.handle_transcribe"),
    (["POST"], "/voice/synthesize", "voice.handle_synthesize"),
    (["GET"], "/voice/config", "voice.handle_voice_config"),
    (["GET"], "/voice/output/config", "voice_output.handle_config"),
    (["PATCH"], "/voice/output/config", "voice_output.handle_update_config"),
    (["GET"], "/voice/output/providers/{provider_id}/options", "voice_output.handle_provider_options"),
    (["POST"], "/voice/output/providers/{provider_id}/validate", "voice_output.handle_provider_validate"),
    (["POST"], "/voice/output/session", "voice_output.handle_create_session"),
    (["GET"], "/voice/realtime/config", "realtime_voice.handle_config"),
    (["PATCH"], "/voice/realtime/config", "realtime_voice.handle_update_config"),
    (["GET"], "/voice/realtime/providers/{provider_id}/options", "realtime_voice.handle_provider_options"),
    (["POST"], "/voice/realtime/providers/{provider_id}/validate", "realtime_voice.handle_provider_validate"),
    (["POST"], "/voice/realtime/session", "realtime_voice.handle_create_session"),
    (["GET"], "/voice/realtime-agent/config", "realtime_agent.handle_config"),
    (["PATCH"], "/voice/realtime-agent/config", "realtime_agent.handle_update_config"),
    (["GET"], "/voice/realtime-agent/providers/{provider_id}/options", "realtime_agent.handle_provider_options"),
    (["POST"], "/voice/realtime-agent/providers/{provider_id}/validate", "realtime_agent.handle_provider_validate"),
    (["POST"], "/voice/realtime-agent/session", "realtime_agent.handle_create_session"),
    (["GET"], "/ping", handle_bridge_ping),
    (["GET"], "/screen", handle_bridge_screen),
    (["GET"], "/screenshot", handle_bridge_screenshot),
    (["GET"], "/get_apps", handle_bridge_get_apps),
    (["GET"], "/apps", handle_bridge_apps_legacy),
    (["GET"], "/current_app", handle_bridge_current_app),
    (["POST"], "/tap", handle_bridge_tap),
    (["POST"], "/tap_text", handle_bridge_tap_text),
    (["POST"], "/long_press", handle_bridge_long_press),
    (["POST"], "/type", handle_bridge_type),
    (["POST"], "/swipe", handle_bridge_swipe),
    (["POST"], "/drag", handle_bridge_drag),
    (["POST"], "/open_app", handle_bridge_open_app),
    (["POST"], "/return_to_hermes", handle_bridge_return_to_hermes),
    (["POST"], "/press_key", handle_bridge_press_key),
    (["POST"], "/scroll", handle_bridge_scroll),
    (["POST"], "/describe_node", handle_bridge_describe_node),
    (["POST"], "/wait", handle_bridge_wait),
    (["POST"], "/setup", handle_bridge_setup),
    (["GET", "POST"], "/clipboard", handle_bridge_clipboard),
    (["POST"], "/media", handle_bridge_media),
    (["POST"], "/find_nodes", handle_bridge_find_nodes),
    (["GET"], "/screen_hash", handle_bridge_screen_hash),
    (["POST"], "/diff_screen", handle_bridge_diff_screen),
    (["POST"], "/send_intent", handle_bridge_send_intent),
    (["POST"], "/broadcast", handle_bridge_broadcast),
    (["GET"], "/events", handle_bridge_events_recent),
    (["POST"], "/events/stream", handle_bridge_events_stream),
    (["GET"], "/location", handle_bridge_location),
    (["POST"], "/search_contacts", handle_bridge_search_contacts),
    (["POST"], "/call", handle_bridge_call),
    (["POST"], "/send_sms", handle_bridge_send_sms),
    (["POST"], "/share_media", handle_bridge_share_media),
    (["POST"], "/send_mms", handle_bridge_send_mms),
    (["GET"], "/bridge/devices", handle_bridge_devices),
    (["POST"], "/bridge/select-active", handle_bridge_select_active),
    (["GET"], "/bridge/status", handle_bridge_status),
    (["GET"], "/bridge/activity", handle_bridge_activity),
    (["GET"], "/media/inspect", handle_media_inspect),
    (["GET"], "/relay/info", handle_relay_info),
    (["POST"], "/relay/model-capabilities", handle_model_capabilities),
    (["GET"], "/relay/security", handle_relay_security_get),
    (["PATCH"], "/relay/security", handle_relay_security_patch),
    (["GET"], "/notifications/recent", handle_notifications_recent),
    (["POST"], "/phone/message", handle_phone_message),
    (["GET"], "/phone/replies", handle_phone_replies),
    (["GET"], "/phone/outbound", handle_phone_outbound),
    (["DELETE"], "/phone/outbound", handle_phone_outbound),
    (["GET"], "/phone/threads", handle_phone_threads),
    (["GET"], "/relay/update-check", handle_relay_update_check),
    (["GET"], "/context/injected", handle_context_injected),
    (["GET"], "/api/profiles/{name}/config", handle_profile_config),
    (["GET"], "/api/profiles/{name}/avatar", handle_profile_avatar),
    (["GET"], "/api/profiles/{name}/skills", handle_profile_skills),
    (["GET"], "/api/profiles/{name}/soul", handle_profile_soul),
    (["GET"], "/api/profiles/{name}/memory", handle_profile_memory),
    (["PUT"], "/api/profiles/{name}/soul", handle_profile_soul_put),
    (["PUT"], "/api/profiles/{name}/memory/{filename}", handle_profile_memory_put),
)

#: ``/voice/*`` WebSocket upgrades — the ported handlers; paths unchanged
#: from ``create_app``'s parity set.
_VOICE_WS_ROUTES: tuple[tuple[str, Callable[..., Any]], ...] = (
    ("/voice/output/{session_id}", _voice_output_ws),
    ("/voice/realtime/{session_id}", _voice_realtime_ws),
    ("/voice/realtime-agent/{session_id}", _voice_realtime_agent_ws),
)


def _add_websocket_route(router: Any, path: str, endpoint: Any) -> None:
    adder = getattr(router, "add_api_websocket_route", None) or getattr(router, "add_websocket_route", None)
    adder(path, endpoint)


def create_router() -> APIRouter:
    """Build the relay router: the WebSocket transport first, then ``create_app``'s
    HTTP table in its original order (fixed paths before wildcards), then the
    pending voice upgrade routes."""
    router = APIRouter()
    for path in ("/transport/ws", "/ws", "/"):
        _add_websocket_route(router, path, transport_ws)
    for methods, path, handler in _HTTP_ROUTES:
        router.add_api_route(path, _endpoint(handler), methods=methods, include_in_schema=False)
    for path, voice_ws in _VOICE_WS_ROUTES:
        _add_websocket_route(router, path, voice_ws)
    return router


#: The router the host mounts at ``/api/plugins/hermes-relay``.
router = create_router()

__all__ = [
    "APIRouter",
    "create_router",
    "router",
    "transport_ws",
]

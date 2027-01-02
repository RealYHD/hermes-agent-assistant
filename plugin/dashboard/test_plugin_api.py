"""Hermetic unit tests for the dashboard plugin's in-process relay router.

The httpx hop to the standalone ``:8767`` listener is gone (Option A): the
relay's Starlette router is mounted into this module's ``router``, and every
management or transport route dispatches to the relay handlers in-process
through ``plugin_api._relay_endpoint``. These tests verify the resulting
contract:

* direct dispatch — which relay route a management/transport path selects,
  and the request the handler would see (session-header rewrite, query,
  body) — with mock-transport tripwires proving no outbound httpx hop exists;
* the transport session-header gates (401) and the 401/403 gating the relay
  handlers now enforce themselves on non-loopback callers;
* Dashboard WebSocket admission guards running before the in-process relay
  socket is invoked, plus pairing/session auth, frame handling and close-code
  propagation over the real ``RelayCore``.

The process-global RelayCore singleton is pinned at module setup with an
isolated config (in-memory sessions, no profile discovery, no Secure Link)
and started on a dedicated portal that owns its lifecycle, so nothing touches
the operator's ``~/.hermes`` state and teardown can shut the core down on the
exact loop its background tasks run on.
"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import AsyncMock, Mock, patch

import httpx
from anyio.from_thread import start_blocking_portal
from fastapi import FastAPI
from fastapi import WebSocket
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from plugin.dashboard import plugin_api
from plugin.relay.config import RelayConfig
from plugin.relay.core import current_core, get_core, reset_core_for_tests

# ---------------------------------------------------------------------------
# Module lifecycle: hermetic env + RelayCore pinned to one owning portal
# ---------------------------------------------------------------------------

_PORTAL_CM: Any = None
_PORTAL: Any = None
_HERMES_HOME_ENV: Any = None
_TMP_HOME: Any = None


def _start_core_lifecycle() -> None:
    """Pin the process-global RelayCore with an isolated config.

    Called from ``setUpModule`` here and from ``test_upstream_ws_guards``'s
    ``setUpModule`` (it exercises the same in-process relay socket), so the
    singleton is always constructed before any test dispatches:

    * ``HERMES_HOME`` redirects into a temp dir — profile/state reads never
      touch the operator's home;
    * ``session_persistence_path=None`` keeps WS-created sessions in memory
      (the default config would persist them into ``~/.hermes``);
    * ``ensure_started()`` runs on one dedicated portal, so its background
      tasks live on a loop that outlives every per-test TestClient and can be
      shut down cleanly afterwards (a foreign loop raises ``RuntimeError:
      Event loop is closed`` when gathering them).
    """
    global _PORTAL_CM, _PORTAL, _HERMES_HOME_ENV, _TMP_HOME
    _TMP_HOME = tempfile.TemporaryDirectory(prefix="hermes-relay-dashboard-tests-")
    _HERMES_HOME_ENV = patch.dict(os.environ, {"HERMES_HOME": _TMP_HOME.name})
    _HERMES_HOME_ENV.start()
    reset_core_for_tests()
    get_core(
        RelayConfig(
            host="127.0.0.1",
            port=0,
            profile_discovery_enabled=False,
            session_persistence_path=None,
            secure_proxy_enabled=False,
            experimental_reach_enabled=False,
        )
    )
    _PORTAL_CM = start_blocking_portal()
    _PORTAL = _PORTAL_CM.__enter__()
    _PORTAL.call(get_core().ensure_started)


def _stop_core_lifecycle() -> None:
    """Shut the core down on its owning portal, then reset the singleton."""
    global _PORTAL_CM, _PORTAL, _HERMES_HOME_ENV, _TMP_HOME
    core = current_core()
    if core is not None and _PORTAL is not None:
        # Per-connection tasks were tracked on per-test portal loops that are
        # already closed; they cannot be gathered from the owning portal.
        # Normal WS disconnect cleanup already removes them — this is the
        # belt-and-braces path for an interrupted test.
        core._client_tasks.clear()
        _PORTAL.call(core.shutdown)
    if _PORTAL_CM is not None:
        _PORTAL_CM.__exit__(None, None, None)
    reset_core_for_tests()
    _PORTAL_CM = _PORTAL = None
    if _HERMES_HOME_ENV is not None:
        _HERMES_HOME_ENV.stop()
        _HERMES_HOME_ENV = None
    if _TMP_HOME is not None:
        _TMP_HOME.cleanup()
        _TMP_HOME = None


def setUpModule() -> None:
    _start_core_lifecycle()


def tearDownModule() -> None:
    _stop_core_lifecycle()


# ---------------------------------------------------------------------------
# Test scaffolding
# ---------------------------------------------------------------------------


def _install_mock_transport(
    test_case: "PluginApiTestCase",
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[httpx.Request]:
    """Replace ``httpx.AsyncClient`` with one backed by a MockTransport.

    Returns a list that the test can inspect post-call. Undo on tearDown.
    Still used by the two routes that legitimately keep an httpx client
    (``/update-check`` → GitHub, ``/remote-access/probe`` → endpoint probes);
    for relay traffic it serves as a tripwire (see ``_install_no_hop_tripwire``).
    """
    captured: list[httpx.Request] = []

    def _capture(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return handler(request)

    transport = httpx.MockTransport(_capture)
    original = httpx.AsyncClient

    class _PatchedClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    httpx.AsyncClient = _PatchedClient  # type: ignore[misc,assignment]
    test_case.addCleanup(lambda: setattr(httpx, "AsyncClient", original))
    return captured


def _install_no_hop_tripwire(test_case: "PluginApiTestCase") -> list[httpx.Request]:
    """Fail loudly if anything opens an outbound httpx hop.

    The :8767 proxy is deleted: relay dispatch must stay in-process. The
    returned list must be empty at the end of the test; any request that
    reaches the mock transport also raises immediately.
    """

    def _boom(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected httpx hop to {request.url}")

    return _install_mock_transport(test_case, _boom)


class _RelayDispatchRecorder:
    """Stand-in for ``plugin_api._relay_endpoint`` — records in-process dispatch.

    Management and transport routes reach the relay through this seam (the
    replacement for the deleted ``_proxy`` / ``_proxy_get`` / httpx hop), so a
    test can assert exactly which relay route was selected and inspect the
    request exactly as the relay handler would receive it: headers after the
    session rewrite, the query string, the serialized body.
    """

    def __init__(
        self,
        *,
        response: Response | None = None,
        capture_body: bool = False,
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self.requests: list[Any] = []
        self.bodies: list[bytes] = []
        self.response = response if response is not None else JSONResponse({"ok": True})
        self.capture_body = capture_body

    def __call__(self, method: str, relay_path: str) -> Any:
        async def endpoint(request: Any) -> Response:
            self.calls.append((method, relay_path))
            self.requests.append(request)
            if self.capture_body:
                self.bodies.append(await request.body())
            return self.response

        return endpoint

    def install(self, test_case: unittest.TestCase) -> "_RelayDispatchRecorder":
        patcher = patch.object(plugin_api, "_relay_endpoint", self)
        patcher.start()
        test_case.addCleanup(patcher.stop)
        return self

    @property
    def last_request(self) -> Any:
        return self.requests[-1]


def _build_client(
    *,
    prefix: str = "",
    peer: tuple[str, int] = ("testclient", 50000),
) -> TestClient:
    """A TestClient over a fresh app mounting the plugin router.

    The default peer is Starlette's non-loopback ``testclient`` — the shape a
    remote caller presents, which the relay handlers now gate with 401/403.
    Pass ``peer=("127.0.0.1", 50000)`` for the co-hosted-dashboard loopback
    branch.
    """
    app = FastAPI()
    app.include_router(plugin_api.router, prefix=prefix)
    return TestClient(app, client=peer)


# The old scaffolding ran a real aiohttp Relay on an OS-assigned loopback
# port and patched ``RELAY_PORT`` so the httpx proxy could reach it. Both the
# listener and the hop are deleted: the relay now runs in this process against
# the RelayCore singleton pinned by ``_start_core_lifecycle``, so the WS
# integration tests below connect straight through the mounted router.


class PluginApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _build_client()


class TransportIngressTests(PluginApiTestCase):
    def test_health_is_the_only_route_without_relay_session_header(self) -> None:
        # Real dispatch: the mounted relay /health handler answers in-process
        # with no session header required — and without any outbound hop.
        captured = _install_no_hop_tripwire(self)
        response = self.client.get("/transport/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertEqual(
            response.json()["dashboard_ingress"]["path"],
            "/api/plugins/hermes-relay/transport",
        )
        self.assertEqual(captured, [])

    def test_real_relay_responses_never_carry_set_cookie(self) -> None:
        """The proxy's response allow-list stripped Set-Cookie; with the hop
        gone that protection rests entirely on "no relay handler emits one".
        Sentinel: a transport dispatch and a mounted-router dispatch, both
        served by the real relay handlers, must come back cookie-free."""
        captured = _install_no_hop_tripwire(self)
        health = self.client.get("/transport/health")
        self.assertEqual(health.status_code, 200)
        self.assertNotIn("set-cookie", health.headers)
        sessions = _build_client(peer=("127.0.0.1", 50000)).get("/sessions")
        self.assertEqual(sessions.status_code, 200)
        self.assertNotIn("set-cookie", sessions.headers)
        self.assertEqual(captured, [])

    def test_get_transport_does_not_wait_for_a_request_body(self) -> None:
        # plugin_api's transport dispatch must never await request.body() for
        # GET ingress: some HTTP/2 proxies withhold the body-complete frame,
        # and awaiting it held /transport/health open until the client's probe
        # timeout. In-process the rule holds at the dispatch layer — the relay
        # handler owns any body read of its own.
        recorder = _RelayDispatchRecorder(response=JSONResponse({"status": "ok"}))
        with patch.object(
            plugin_api.Request,
            "body",
            new=AsyncMock(side_effect=AssertionError("GET body must not be read")),
        ), patch.object(plugin_api, "_relay_endpoint", recorder):
            response = self.client.get("/transport/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(recorder.calls, [("GET", "/health")])

    def test_client_route_requires_separate_relay_session_header(self) -> None:
        response = self.client.get("/transport/sessions")
        self.assertEqual(response.status_code, 401)
        self.assertIn("relay session", response.json()["detail"])

    def test_session_header_is_rewritten_and_dashboard_auth_is_not_forwarded(self) -> None:
        recorder = _RelayDispatchRecorder(response=JSONResponse({"providers": []}))
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            response = self.client.get(
                "/transport/usage/providers?profile=victor",
                headers={
                    plugin_api._TRANSPORT_SESSION_HEADER: "relay-token",
                    "Authorization": "Bearer dashboard-token",
                    # The old proxy's request allow-list dropped Cookie along
                    # with Authorization; _apply_session_auth now keeps that
                    # promise in-process (asserted below), so the outer
                    # Dashboard credential reaches no relay handler.
                    "Cookie": "session=dashboard-cookie",
                },
            )
        self.assertEqual(response.status_code, 200)
        # Direct dispatch to the relay route the transport path names.
        self.assertEqual(recorder.calls, [("GET", "/usage/providers")])
        headers = recorder.last_request.headers
        # The dashboard's own credential is replaced by the relay session —
        # exactly what the proxy's header allow-list used to guarantee.
        self.assertEqual(headers["Authorization"], "Bearer relay-token")
        # ...and the dashboard's cookie is dropped outright, the second
        # credential that allow-list stripped. No relay handler reads Cookie
        # (only secure_proxy does), but the docstring promised the drop, so
        # the behavior now carries the assertion instead of prose.
        self.assertNotIn("Cookie", headers)
        # The ingress header itself now stays in the scope: in-process there
        # is no hop left to rebuild a header set, so _apply_session_auth only
        # swaps Authorization and drops Cookie. No relay handler reads this
        # header — assert it survives the rewrite uncorrupted instead.
        self.assertEqual(
            headers[plugin_api._TRANSPORT_SESSION_HEADER], "relay-token",
        )
        # No hop → no hop credential: the deleted proxy-secret header must
        # not reappear on the in-process request (this test never sends it).
        self.assertNotIn("X-Hermes-Dashboard-Proxy-Secret", headers)
        # The query string reaches the handler untouched.
        self.assertEqual(recorder.last_request.query_params["profile"], "victor")

    def test_binary_body_and_partial_status_pass_through_dispatch(self) -> None:
        """Migrated from ``test_binary_body_status_and_safe_response_headers_are_preserved``.

        The proxy's response-header allow-list (which stripped e.g. Set-Cookie)
        died with the hop — in-process the relay handler's response is returned
        verbatim, and no relay handler emits Set-Cookie. The contract that
        remains and is asserted here: the binary request body reaches the
        relay handler byte-for-byte, and a non-2xx partial status with its
        Content-Range and Content-Type comes back untouched.
        """
        payload = b"\x00voice-bytes\xff"
        relay_response = Response(
            content=b"partial",
            status_code=206,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Range": "bytes 0-6/7",
            },
        )
        recorder = _RelayDispatchRecorder(response=relay_response, capture_body=True)
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            response = self.client.post(
                "/transport/voice/transcribe",
                content=payload,
                headers={plugin_api._TRANSPORT_SESSION_HEADER: "relay-token"},
            )
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, b"partial")
        self.assertEqual(response.headers["content-range"], "bytes 0-6/7")
        self.assertEqual(response.headers["content-type"], "application/octet-stream")
        self.assertEqual(recorder.calls, [("POST", "/voice/transcribe")])
        self.assertEqual(recorder.bodies, [payload])

    def test_dynamic_profile_path_reaches_relay_route_decoded(self) -> None:
        """Migrated from ``test_dynamic_profile_path_is_encoded_for_fixed_loopback_hop``.

        Percent-encoding the dynamic segment only mattered for re-serialising
        the path onto the fixed ``127.0.0.1:8767`` URL — deleted with the hop.
        In-process the router matches ``/transport/api/profiles/{name}/soul``
        directly and hands the decoded path parameter to the relay endpoint.
        """
        recorder = _RelayDispatchRecorder(response=JSONResponse({"content": "soul"}))
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            response = self.client.get(
                "/transport/api/profiles/my%20profile/soul",
                headers={plugin_api._TRANSPORT_SESSION_HEADER: "relay-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"content": "soul"})
        self.assertEqual(recorder.calls, [("GET", "/api/profiles/{name}/soul")])
        self.assertEqual(recorder.last_request.path_params["name"], "my profile")

    def test_admin_and_wildcard_routes_are_not_mounted(self) -> None:
        headers = {plugin_api._TRANSPORT_SESSION_HEADER: "relay-token"}
        for method, path in (
            ("POST", "/transport/pairing/register"),
            ("GET", "/transport/media/inspect"),
            ("GET", "/transport/bridge/activity"),
            ("POST", "/transport/desktop/android_tap"),
            ("PATCH", "/transport/relay/security"),
            ("POST", "/transport/phone/message"),
        ):
            with self.subTest(path=path):
                response = self.client.request(method, path, headers=headers)
                self.assertEqual(response.status_code, 404)

    def test_wrong_method_does_not_fall_through_to_loopback(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("disallowed method must not reach Relay")

        _install_mock_transport(self, handler)
        response = self.client.delete(
            "/transport/media/upload",
            headers={plugin_api._TRANSPORT_SESSION_HEADER: "relay-token"},
        )
        self.assertEqual(response.status_code, 405)

    def test_oversized_transport_request_is_rejected_by_relay_body_gate(self) -> None:
        """Migrated from ``test_oversized_relay_response_is_rejected_from_content_length``.

        The 64MiB response cap belonged to the deleted proxy hop: responses
        now stream from the relay handlers with no plugin-side limit. Its
        documented replacement (see plugin_api's module docstring) is the
        relay's own request gate — bodies over 2MiB are refused with 413
        before any handler runs, instead of the hop's 502 "size limit".
        """
        oversized = b"x" * (2 * 1024 * 1024 + 1)
        response = self.client.post(
            "/transport/voice/transcribe",
            content=oversized,
            headers={plugin_api._TRANSPORT_SESSION_HEADER: "relay-token"},
        )
        self.assertEqual(response.status_code, 413)


class DashboardWebSocketGuardDiscoveryTests(unittest.TestCase):
    def test_loaded_chat_guards_admit_without_legacy_facade_exports(self) -> None:
        allowed = Mock(return_value=True)
        authed = Mock(return_value=True)
        modules = {
            "hermes_cli.web_server": SimpleNamespace(),
            "hermes_cli.web_server_chat": SimpleNamespace(
                _ws_request_is_allowed=allowed, _ws_auth_ok=authed,
            ),
        }
        with patch.object(plugin_api.sys, "modules", modules):
            self.assertEqual(plugin_api._dashboard_ws_guards(), (allowed, authed))

    def test_legacy_hosts_retain_complete_guard_pair(self) -> None:
        for name in ("hermes_cli.web_server", "legacy.web_server"):
            with self.subTest(name=name):
                guards = (Mock(), Mock())
                module = SimpleNamespace(
                    _ws_request_is_allowed=guards[0], _ws_auth_ok=guards[1],
                )
                with patch.object(plugin_api.sys, "modules", {name: module}):
                    self.assertEqual(plugin_api._dashboard_ws_guards(), guards)

    def test_current_owner_takes_precedence_over_stale_facade(self) -> None:
        guards = (Mock(return_value=False), Mock(return_value=False))
        modules = {
            "hermes_cli.web_server_chat": SimpleNamespace(
                _ws_request_is_allowed=guards[0], _ws_auth_ok=guards[1],
            ),
            "hermes_cli.web_server": SimpleNamespace(
                _ws_request_is_allowed=Mock(return_value=True),
                _ws_auth_ok=Mock(return_value=True),
            ),
        }
        with patch.object(plugin_api.sys, "modules", modules):
            self.assertEqual(plugin_api._dashboard_ws_guards(), guards)

    def test_missing_or_partial_contracts_fail_closed_without_mixing(self) -> None:
        complete = SimpleNamespace(_ws_request_is_allowed=Mock(), _ws_auth_ok=Mock())
        for modules in (
            {},
            {"hermes_cli.web_server_chat": SimpleNamespace()},
            {
                "hermes_cli.web_server_chat": SimpleNamespace(_ws_auth_ok=Mock()),
                "hermes_cli.web_server": complete,
            },
            {
                "hermes_cli.web_server_chat": SimpleNamespace(
                    _ws_auth_ok=True, _ws_request_is_allowed=Mock(),
                ),
                "hermes_cli.web_server": complete,
            },
            {
                "hermes_cli.web_server": SimpleNamespace(_ws_auth_ok=Mock()),
                "legacy.web_server": SimpleNamespace(_ws_request_is_allowed=Mock()),
            },
        ):
            with self.subTest(modules=tuple(modules)):
                with patch.object(plugin_api.sys, "modules", modules):
                    self.assertIsNone(plugin_api._dashboard_ws_guards())


class TransportWebSocketAdmissionTests(unittest.IsolatedAsyncioTestCase):
    class _Socket:
        def __init__(self) -> None:
            self.closed: tuple[int, str] | None = None
            self.headers: dict[str, str] = {}

        async def close(self, code: int, reason: str) -> None:
            self.closed = (code, reason)

    async def test_missing_upstream_private_helpers_fails_closed(self) -> None:
        socket = self._Socket()
        with patch.object(plugin_api, "_dashboard_plugin_is_enabled", return_value=True), patch.object(
            plugin_api, "_dashboard_ws_guards", return_value=None
        ):
            selected = await plugin_api._admit_transport_websocket(socket)  # type: ignore[arg-type]
        self.assertIsNone(selected)
        self.assertEqual(socket.closed[0], 1011)  # type: ignore[index]

    async def test_request_and_auth_guards_run_before_admission(self) -> None:
        socket = self._Socket()
        socket._hermes_ws_subprotocol = "hermes-gateway-v1"  # type: ignore[attr-defined]
        socket.headers["sec-websocket-protocol"] = "hermes-gateway-v1"
        request_allowed = Mock(return_value=True)
        auth_ok = Mock(return_value=True)
        with patch.object(
            plugin_api, "_dashboard_plugin_is_enabled", return_value=True
        ), patch.object(
            plugin_api,
            "_dashboard_ws_guards",
            return_value=(request_allowed, auth_ok),
        ):
            selected = await plugin_api._admit_transport_websocket(socket)  # type: ignore[arg-type]
        self.assertEqual(selected, "hermes-gateway-v1")
        self.assertIsNone(socket.closed)
        request_allowed.assert_called_once_with(socket)
        auth_ok.assert_called_once_with(socket)

    async def test_request_denial_does_not_consume_ticket(self) -> None:
        socket = self._Socket()
        auth = Mock(return_value=True)
        with patch.object(plugin_api, "_dashboard_plugin_is_enabled", return_value=True), patch.object(
            plugin_api, "_dashboard_ws_guards", return_value=(lambda _ws: False, auth)
        ):
            self.assertIsNone(await plugin_api._admit_transport_websocket(socket))  # type: ignore[arg-type]
        self.assertEqual(socket.closed[0], 1008)  # type: ignore[index]
        auth.assert_not_called()

    async def test_guard_exception_fails_closed_without_auth_fallback(self) -> None:
        for failing_guard in (0, 1):
            with self.subTest(failing_guard=failing_guard):
                socket = self._Socket()
                guards = [Mock(return_value=True), Mock(return_value=True)]
                guards[failing_guard].side_effect = RuntimeError("guard unavailable")
                with patch.object(plugin_api, "_dashboard_plugin_is_enabled", return_value=True), patch.object(
                    plugin_api, "_dashboard_ws_guards", return_value=tuple(guards)
                ):
                    self.assertIsNone(await plugin_api._admit_transport_websocket(socket))  # type: ignore[arg-type]
                self.assertEqual(socket.closed[0], 1011)  # type: ignore[index]
                if failing_guard == 0:
                    guards[1].assert_not_called()

    async def test_failed_dashboard_ticket_is_policy_close(self) -> None:
        socket = self._Socket()
        with patch.object(
            plugin_api, "_dashboard_plugin_is_enabled", return_value=True
        ), patch.object(
            plugin_api,
            "_dashboard_ws_guards",
            return_value=(lambda _ws: True, lambda _ws: False),
        ):
            await plugin_api._admit_transport_websocket(socket)  # type: ignore[arg-type]
        self.assertEqual(socket.closed[0], 1008)  # type: ignore[index]

    async def test_disabled_plugin_is_rejected_before_dashboard_ticket_consumption(self) -> None:
        socket = self._Socket()
        guards = Mock()
        with patch.object(plugin_api, "_dashboard_plugin_is_enabled", return_value=False), patch.object(
            plugin_api, "_dashboard_ws_guards", guards
        ):
            await plugin_api._admit_transport_websocket(socket)  # type: ignore[arg-type]
        self.assertEqual(socket.closed[0], 1008)  # type: ignore[index]
        guards.assert_not_called()


class TransportWebSocketIntegrationTests(unittest.TestCase):
    """Dashboard admission → in-process ``routes.transport_ws`` (no proxy hop).

    Migrated from the aiohttp-on-a-port fixture: the relay now runs in this
    process, so pairing/session auth, ping/pong and frame handling exercise
    the real RelayCore singleton pinned by ``_start_core_lifecycle``, and a
    per-test spy proves denied upgrades never reach the relay socket.
    """

    prefix = "/base/api/plugins/hermes-relay"

    def setUp(self) -> None:
        enabled = patch.object(
            plugin_api, "_dashboard_plugin_is_enabled", return_value=True
        )
        enabled.start()
        self.addCleanup(enabled.stop)
        self.core = get_core()
        self.transport_ws_calls = self._spy_relay_transport_ws()

    def _spy_relay_transport_ws(self) -> list[Any]:
        """Record every hand-off to the in-process relay socket.

        ``_run_relay_websocket`` may invoke ``routes.transport_ws`` only after
        admission succeeds — the old suite asserted the same boundary against
        an aiohttp relay client ("denied before relay connect").
        """
        routes = plugin_api._relay_routes()
        real = routes.transport_ws
        calls: list[Any] = []

        async def spy(websocket: WebSocket) -> None:
            calls.append(websocket)
            await real(websocket)

        patcher = patch.object(routes, "transport_ws", spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    @staticmethod
    def _auth_payload(**payload: str) -> dict[str, object]:
        return {
            "channel": "system",
            "type": "auth",
            "id": "auth-1",
            "payload": {
                "device_name": "Hermetic phone",
                "device_id": "hermetic-phone-1",
                **payload,
            },
        }

    def _client(self) -> TestClient:
        app = FastAPI()
        app.include_router(plugin_api.router, prefix=self.prefix)
        return TestClient(app)

    def test_prefixed_ingress_pairs_reconnects_and_runs_guards_before_accept(self) -> None:
        pairing_code = "AAA111"
        self.assertTrue(self.core.pairing.register_code(pairing_code))
        guard_events: list[tuple[str, str]] = []

        def request_allowed(websocket: WebSocket) -> bool:
            guard_events.append(("request", websocket.application_state.name))
            return True

        def auth_ok(websocket: WebSocket) -> bool:
            guard_events.append(("auth", websocket.application_state.name))
            return True

        path = f"{self.prefix}/transport/ws"
        with patch.object(
            plugin_api,
            "_dashboard_ws_guards",
            return_value=(request_allowed, auth_ok),
        ), self._client() as client:
            with client.websocket_connect(path) as socket:
                socket.send_json(self._auth_payload(pairing_code=pairing_code))
                paired = socket.receive_json()
                self.assertEqual(paired["type"], "auth.ok")
                session_token = paired["payload"]["session_token"]

                # Binary frames are not part of the relay protocol (TEXT-only,
                # mirroring the aiohttp loop): they must not kill the pipe —
                # the ping behind them still gets its pong.
                socket.send_bytes(b"relay-binary-frame")
                socket.send_json(
                    {
                        "channel": "system",
                        "type": "ping",
                        "id": "ping-1",
                        "payload": {"ts": 42},
                    }
                )
                pong = socket.receive_json()
                self.assertEqual(pong["type"], "pong")
                self.assertEqual(pong["id"], "ping-1")
                self.assertEqual(pong["payload"]["ts"], 42)

            with client.websocket_connect(path) as socket:
                socket.send_json(self._auth_payload(session_token=session_token))
                reconnected = socket.receive_json()
                self.assertEqual(reconnected["type"], "auth.ok")
                self.assertEqual(
                    reconnected["payload"]["session_token"], session_token
                )

        self.assertEqual(
            guard_events,
            [
                ("request", "CONNECTING"),
                ("auth", "CONNECTING"),
                ("request", "CONNECTING"),
                ("auth", "CONNECTING"),
            ],
        )
        # Both admitted connections were handed to the relay socket.
        self.assertEqual(len(self.transport_ws_calls), 2)
        deadline = time.monotonic() + 2
        while self.core.client_count and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.core.client_count, 0)

    def test_binary_frames_skipped_and_relay_close_reaches_client(self) -> None:
        """Migrated from ``test_binary_and_relay_close_are_forwarded_bidirectionally``.

        The generic ``/echo`` proxy websocket (and its bidirectional frame
        forwarder) was deleted with the :8767 hop — ``/transport/ws`` is now
        the relay's own TEXT-only protocol socket. What must hold in the new
        contract: a binary frame is skipped without killing the connection
        (aiohttp parity), and a relay-side close — here the 4MiB per-message
        gate, close code 1009 — propagates through the Dashboard admission
        wrapper to the client.
        """
        guards = (lambda _ws: True, lambda _ws: True)
        pairing_code = "BBB222"
        self.assertTrue(self.core.pairing.register_code(pairing_code))
        path = f"{self.prefix}/transport/ws"
        with patch.object(
            plugin_api, "_dashboard_ws_guards", return_value=guards
        ), self._client() as client:
            with client.websocket_connect(path) as socket:
                socket.send_json(self._auth_payload(pairing_code=pairing_code))
                self.assertEqual(socket.receive_json()["type"], "auth.ok")

                socket.send_bytes(b"\x00relay\xff")
                socket.send_json(
                    {
                        "channel": "system",
                        "type": "ping",
                        "id": "ping-2",
                        "payload": {"ts": 7},
                    }
                )
                self.assertEqual(socket.receive_json()["type"], "pong")

                socket.send_text("x" * (plugin_api._TRANSPORT_WS_LIMIT + 1))
                close = socket.receive()
                self.assertEqual(close["type"], "websocket.close")
                self.assertEqual(close["code"], 1009)

        self.assertEqual(len(self.transport_ws_calls), 1)

    def test_single_use_ticket_replay_is_denied_before_relay_connect(self) -> None:
        tickets = {"fresh-ticket"}
        guard_events: list[str] = []

        def request_allowed(_websocket: WebSocket) -> bool:
            guard_events.append("request")
            return True

        def auth_ok(websocket: WebSocket) -> bool:
            guard_events.append("auth")
            protocols = {
                item.strip()
                for item in websocket.headers.get(
                    "sec-websocket-protocol", ""
                ).split(",")
            }
            credential = next(
                (
                    item.removeprefix("hermes-gateway-ticket.")
                    for item in protocols
                    if item.startswith("hermes-gateway-ticket.")
                ),
                "",
            )
            if "hermes-gateway-v1" not in protocols or credential not in tickets:
                return False
            tickets.remove(credential)
            websocket._hermes_ws_subprotocol = "hermes-gateway-v1"  # type: ignore[attr-defined]
            return True

        subprotocols = [
            "hermes-gateway-v1",
            "hermes-gateway-ticket.fresh-ticket",
        ]
        path = f"{self.prefix}/transport/ws"
        with patch.object(
            plugin_api,
            "_dashboard_ws_guards",
            return_value=(request_allowed, auth_ok),
        ), self._client() as client:
            with client.websocket_connect(path, subprotocols=subprotocols) as socket:
                self.assertEqual(socket.accepted_subprotocol, "hermes-gateway-v1")
                socket.send_json(
                    self._auth_payload(
                        session_token=self.core.sessions.create_session(
                            "Hermetic phone", "hermetic-phone-1"
                        ).token
                    )
                )
                self.assertEqual(socket.receive_json()["type"], "auth.ok")

            with self.assertRaises(WebSocketDisconnect) as denied:
                with client.websocket_connect(path, subprotocols=subprotocols):
                    pass
            self.assertEqual(denied.exception.code, 1008)

        self.assertEqual(guard_events, ["request", "auth", "request", "auth"])
        # The replayed ticket never reached the relay: exactly the first,
        # admitted connection was handed to routes.transport_ws.
        self.assertEqual(len(self.transport_ws_calls), 1)

    def test_missing_dashboard_helpers_denies_upgrade_without_relay_client(self) -> None:
        path = f"{self.prefix}/transport/ws"
        with patch.object(
            plugin_api, "_dashboard_ws_guards", return_value=None
        ), self._client() as client:
            with self.assertRaises(WebSocketDisconnect) as denied:
                with client.websocket_connect(path):
                    pass
        self.assertEqual(denied.exception.code, 1011)
        self.assertEqual(self.core.client_count, 0)
        # Denied before admission → the relay socket was never invoked.
        self.assertEqual(self.transport_ws_calls, [])

    # --- /transport/voice/* — the Android ingress voice upgrades -----------

    def _spy_voice_ws(self, handler_name: str) -> list[dict[str, Any]]:
        """Record hand-offs to one ported ``routes`` voice handler.

        The /transport/voice/* alias must reach the handler the pre-Option-A
        proxy dialed over loopback — the migration once called a never-ported
        helper instead and raised ``AttributeError`` through the upgrade.
        The spy captures the credential the handler would read at hand-off
        time and accepts so the session can close cleanly.
        """
        routes = plugin_api._relay_routes()
        calls: list[dict[str, Any]] = []

        async def spy(websocket: WebSocket) -> None:
            calls.append(
                {
                    "authorization": websocket.headers.get("authorization"),
                    "cookie": websocket.headers.get("cookie"),
                    "session_id": websocket.path_params.get("session_id"),
                }
            )
            await websocket.accept()

        patcher = patch.object(routes, handler_name, spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_transport_voice_upgrades_reach_the_ported_voice_handlers(self) -> None:
        """Regression: each /transport/voice/* upgrade must hand off to its
        routes.py voice handler (no AttributeError), with the ingress session
        rewritten into ``Authorization: Bearer`` and no outer Cookie."""
        guards = (Mock(return_value=True), Mock(return_value=True))
        cases = (
            ("output", "_voice_output_ws"),
            ("realtime", "_voice_realtime_ws"),
            ("realtime-agent", "_voice_realtime_agent_ws"),
        )
        with patch.object(
            plugin_api, "_dashboard_ws_guards", return_value=guards
        ), self._client() as client:
            for segment, handler_name in cases:
                with self.subTest(segment=segment):
                    calls = self._spy_voice_ws(handler_name)
                    session_id = f"sess-{segment}-" + "a" * 16
                    with client.websocket_connect(
                        f"{self.prefix}/transport/voice/{segment}/{session_id}",
                        headers={
                            plugin_api._TRANSPORT_SESSION_HEADER: "relay-token",
                            "Cookie": "session=dashboard-cookie",
                        },
                    ):
                        pass
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(
                        calls[0]["authorization"], "Bearer relay-token"
                    )
                    self.assertIsNone(calls[0]["cookie"])
                    self.assertEqual(calls[0]["session_id"], session_id)
        # Both guards admitted every one of the three upgrades, and the main
        # relay transport socket — a different route, a different contract —
        # was never touched.
        self.assertEqual(guards[0].call_count, len(cases))
        self.assertEqual(guards[1].call_count, len(cases))
        self.assertEqual(self.transport_ws_calls, [])

    def test_transport_voice_gates_run_before_the_voice_handler(self) -> None:
        """Malformed session id fails before the Dashboard guards; a missing
        ingress session header fails right after them — either way the voice
        handler never receives the socket."""
        guards = (Mock(return_value=True), Mock(return_value=True))
        calls = self._spy_voice_ws("_voice_output_ws")
        with patch.object(
            plugin_api, "_dashboard_ws_guards", return_value=guards
        ), self._client() as client:
            with self.assertRaises(WebSocketDisconnect) as denied:
                with client.websocket_connect(
                    f"{self.prefix}/transport/voice/output/too-short"
                ):
                    pass
            self.assertEqual(denied.exception.code, 1008)
            guards[0].assert_not_called()

            with self.assertRaises(WebSocketDisconnect) as denied:
                with client.websocket_connect(
                    f"{self.prefix}/transport/voice/output/{'b' * 32}"
                ):
                    pass
            self.assertEqual(denied.exception.code, 1008)
            guards[0].assert_called_once()
        self.assertEqual(calls, [])

    def test_transport_voice_echoes_guard_selected_subprotocol(self) -> None:
        """The guard-selected subprotocol is echoed at accept before hand-off
        (the old proxy did the same), and the handler's own accept becomes a
        no-op instead of a double-accept crash."""
        def request_allowed(_websocket: WebSocket) -> bool:
            return True

        def auth_ok(websocket: WebSocket) -> bool:
            # setattr: the real dashboard guard stashes its selection here and
            # _admit_transport_websocket reads it back via getattr.
            setattr(websocket, "_hermes_ws_subprotocol", "hermes-gateway-v1")
            return True

        calls = self._spy_voice_ws("_voice_output_ws")
        with patch.object(
            plugin_api,
            "_dashboard_ws_guards",
            return_value=(request_allowed, auth_ok),
        ), self._client() as client:
            with client.websocket_connect(
                f"{self.prefix}/transport/voice/output/{'c' * 32}",
                headers={
                    plugin_api._TRANSPORT_SESSION_HEADER: "relay-token",
                    "sec-websocket-protocol": "hermes-gateway-v1",
                },
            ) as socket:
                self.assertEqual(
                    socket.accepted_subprotocol, "hermes-gateway-v1"
                )
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            calls[0]["authorization"], "Bearer relay-token"
        )
        self.assertEqual(self.transport_ws_calls, [])

# ---------------------------------------------------------------------------
# Management routes: direct dispatch to the relay, in-process
# ---------------------------------------------------------------------------


class OverviewTests(PluginApiTestCase):
    def test_overview_dispatches_to_relay_info_in_process(self) -> None:
        payload = {"version": "0.5.0", "uptime_seconds": 42, "health": "ok"}
        captured = _install_no_hop_tripwire(self)
        recorder = _RelayDispatchRecorder(response=JSONResponse(payload))
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            resp = self.client.get("/overview")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), payload)
        # Direct dispatch: /overview → relay GET /relay/info, no hop.
        self.assertEqual(recorder.calls, [("GET", "/relay/info")])
        self.assertEqual(captured, [])

    def test_overview_gates_non_loopback_caller_without_relay_session(self) -> None:
        # Real dispatch: handle_relay_info's bearer gate now surfaces
        # directly from the in-process relay.
        resp = self.client.get("/overview")
        self.assertEqual(resp.status_code, 401)
        self.assertIn("Bearer", resp.json()["detail"])


class SessionsTests(PluginApiTestCase):
    def test_sessions_served_by_mounted_relay_router_in_process(self) -> None:
        # GET /sessions is no longer proxied: the relay router mounted into
        # this app serves it directly — the co-hosted-dashboard branch
        # (loopback caller, no bearer) of handle_sessions_list.
        captured = _install_no_hop_tripwire(self)
        loopback_client = _build_client(peer=("127.0.0.1", 50000))
        resp = loopback_client.get("/sessions")
        self.assertEqual(resp.status_code, 200)
        self.assertIsInstance(resp.json()["sessions"], list)
        self.assertEqual(captured, [])

    def test_sessions_require_relay_bearer_for_non_loopback_callers(self) -> None:
        # Real dispatch on the mounted route: the relay's 401 gate answers
        # straight through (raw relay body, not a proxy translation).
        resp = self.client.get("/sessions")
        self.assertEqual(resp.status_code, 401)
        self.assertIn("Bearer", resp.text)


class ProviderUsageTests(PluginApiTestCase):
    def test_reads_active_credential_from_live_dashboard_session(self) -> None:
        profile_home = Path("/profiles/victor").resolve()
        provider_usage = SimpleNamespace(
            resolve_profile_home=lambda _config, _profile: profile_home,
            collect_provider_usage=AsyncMock(
                return_value={"schema_version": 2, "providers": []}
            ),
        )
        hooks = SimpleNamespace(
            resolve_live_active_credential=lambda _session: {
                "profile_home": profile_home,
                "provider_id": "openai-codex",
                "credential_id": "entry-2",
            }
        )

        with patch.object(
            plugin_api,
            "_plugin_module",
            side_effect=lambda name: hooks if name == "hooks" else provider_usage,
        ):
            response = self.client.get(
                "/provider-usage",
                params={"profile": "victor", "session_id": "session-2"},
            )

        self.assertEqual(response.status_code, 200)
        provider_usage.collect_provider_usage.assert_awaited_once_with(
            profile_home=profile_home,
            session_id="session-2",
            active_credential_id="entry-2",
        )


class BridgeActivityTests(PluginApiTestCase):
    def test_limit_param_is_forwarded(self) -> None:
        recorder = _RelayDispatchRecorder(response=JSONResponse({"activity": []}))
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            resp = self.client.get("/bridge-activity", params={"limit": 5})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"activity": []})
        # Direct dispatch: /bridge-activity → relay GET /bridge/activity,
        # with the caller's query string preserved.
        self.assertEqual(recorder.calls, [("GET", "/bridge/activity")])
        self.assertEqual(recorder.last_request.url.query, "limit=5")

    def test_no_limit_param_omits_query(self) -> None:
        recorder = _RelayDispatchRecorder(response=JSONResponse({"activity": []}))
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            resp = self.client.get("/bridge-activity")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(recorder.calls, [("GET", "/bridge/activity")])
        self.assertEqual(recorder.last_request.url.query, "")

    def test_non_loopback_caller_is_forbidden_by_relay_handler(self) -> None:
        # Real dispatch: the relay handler's loopback gate answers directly —
        # the new 403 surface that used to be invisible behind the proxy.
        resp = self.client.get("/bridge-activity")
        self.assertEqual(resp.status_code, 403)
        self.assertIn("loopback only", resp.json()["detail"])


class MediaTests(PluginApiTestCase):
    def test_include_expired_flag_forwards_true(self) -> None:
        recorder = _RelayDispatchRecorder(response=JSONResponse({"media": []}))
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            resp = self.client.get("/media", params={"include_expired": "true"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"media": []})
        self.assertEqual(recorder.calls, [("GET", "/media/inspect")])
        self.assertEqual(
            recorder.last_request.query_params.get("include_expired"), "true"
        )

    def test_non_loopback_caller_is_forbidden_by_relay_handler(self) -> None:
        # Real dispatch: handle_media_inspect's loopback gate surfaces
        # directly from the in-process relay.
        resp = self.client.get("/media", params={"include_expired": "true"})
        self.assertEqual(resp.status_code, 403)
        self.assertIn("loopback only", resp.json()["detail"])


# ---------------------------------------------------------------------------
# Push stub — no network call
# ---------------------------------------------------------------------------


class PushTests(PluginApiTestCase):
    def test_push_is_static_and_hits_no_network(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError("push endpoint must not touch the network")

        captured = _install_mock_transport(self, handler)
        resp = self.client.get("/push")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["configured"], False)
        self.assertIn("FCM", body["reason"])
        self.assertEqual(len(captured), 0)


# ---------------------------------------------------------------------------
# Relay status passthrough — what survives from the old error translation
# ---------------------------------------------------------------------------
#
# The proxy's connect/timeout/5xx → 502 "relay unreachable at 127.0.0.1:PORT"
# translation died with the :8767 hop: in-process there is no relay that can
# be unreachable. What the dispatcher still guarantees is asserted below —
# relay statuses pass through verbatim, and a route the in-process table does
# not serve fails closed with 502 instead of falling through.


class RelayErrorTests(PluginApiTestCase):
    def test_relay_404_passes_through(self) -> None:
        recorder = _RelayDispatchRecorder(
            response=Response(content=b'{"error": "not found"}', status_code=404)
        )
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            resp = self.client.get("/overview")
        self.assertEqual(resp.status_code, 404)
        # FastAPI wraps HTTPException detail in {"detail": ...}.
        self.assertEqual(resp.json(), {"detail": {"error": "not found"}})
        self.assertEqual(recorder.calls, [("GET", "/relay/info")])

    def test_relay_5xx_passes_through_with_relay_status(self) -> None:
        """Migrated from ``test_relay_5xx_becomes_502``.

        The hop translated relay 5xx into 502 "relay unreachable"; in-process
        ``_relay_json`` keeps the relay's own status and body detail.
        """
        recorder = _RelayDispatchRecorder(
            response=Response(content=b"relay overloaded", status_code=503)
        )
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            resp = self.client.get("/overview")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["detail"], "relay overloaded")

    def test_management_dispatch_opens_no_hop_that_could_time_out(self) -> None:
        """Migrated from ``test_timeout_becomes_502_with_informative_detail``.

        The hop's timeout → 502 translation cannot exist anymore: dispatch
        runs the relay handler in the same process. Proven here with an
        httpx tripwire (any outbound hop fails the test) while a loopback
        caller — the shape the Dashboard presents in production — receives
        the real relay ``/relay/info`` payload.
        """
        captured = _install_no_hop_tripwire(self)
        loopback_client = _build_client(peer=("127.0.0.1", 50000))
        resp = loopback_client.get("/overview")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("protocol_version", resp.json())
        self.assertEqual(captured, [])

    def test_unroutable_relay_dispatch_fails_closed_with_502(self) -> None:
        """Migrated from ``test_connection_error_becomes_502``.

        A refused connection to the deleted listener is impossible now; the
        remaining failure surface is a route the in-process table does not
        serve. That must fail closed with 502 and an informative detail
        rather than falling through to another path.
        """
        routes = plugin_api._relay_routes()
        with patch.object(routes, "_HTTP_ROUTES", ()), patch.object(
            plugin_api, "_RELAY_ENDPOINTS", {}
        ):
            resp = self.client.get("/overview")
        self.assertEqual(resp.status_code, 502)
        detail = resp.json()["detail"]
        self.assertIn("relay route not available", detail)
        self.assertIn("/relay/info", detail)


class PairingRouteTests(PluginApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        import tempfile

        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        original = plugin_api._hermes_home
        plugin_api._hermes_home = lambda: Path(self._tmpdir.name)
        self.addCleanup(lambda: setattr(plugin_api, "_hermes_home", original))

    @staticmethod
    def _mint_recorder() -> _RelayDispatchRecorder:
        """Capture the body POST /pairing would dispatch to /pairing/mint.

        The old suite asserted against ``_proxy``'s ``json=`` kwarg; the
        in-process seam serializes the normalized body onto the request, so
        reading it back from the captured request verifies the same contract.
        """
        return _RelayDispatchRecorder(
            response=JSONResponse({"ok": True}), capture_body=True
        )

    def _forwarded(self, recorder: _RelayDispatchRecorder) -> dict:
        self.assertEqual(recorder.calls, [("POST", "/pairing/mint")])
        import json

        return json.loads(recorder.bodies[0])

    def test_cli_ui_invite_explicitly_includes_direct_relay_compatibility(self) -> None:
        recorder = self._mint_recorder()
        with patch.object(plugin_api, "_relay_endpoint", recorder), patch(
            "plugin.pair.read_server_config",
            return_value={"enabled": False, "host": "192.168.1.50", "port": 8642, "tls": False},
        ), patch(
            "plugin.pair.read_relay_config",
            return_value={"host": "192.168.1.50", "port": 8767, "tls": False},
        ):
            response = self.client.post("/pairing", json={
                "mode": "lan", "legacy_direct_relay": True,
                "dashboard_url": "http://192.168.1.50:9119",
            })
        self.assertEqual(response.status_code, 200)
        forwarded = self._forwarded(recorder)
        self.assertTrue(forwarded["legacy_direct_relay"])
        self.assertFalse(forwarded["api_enabled"])
        direct = [route for route in forwarded["endpoints"] if route["role"] == "legacy_direct"]
        self.assertEqual(direct[0]["relay"]["url"], "ws://192.168.1.50:8767")

    def test_cli_ui_invite_does_not_infer_public_relay_from_dashboard_origin(self) -> None:
        recorder = self._mint_recorder()
        with patch.object(plugin_api, "_relay_endpoint", recorder), patch(
            "plugin.pair.read_server_config",
            return_value={"enabled": False, "host": "192.168.1.50", "port": 8642, "tls": False},
        ), patch(
            "plugin.pair.read_relay_config",
            return_value={"host": "192.168.1.50", "port": 8767, "tls": False},
        ), patch("plugin.pair._tailscale_status", return_value=None):
            response = self.client.post("/pairing", json={
                "mode": "auto", "legacy_direct_relay": True,
                "dashboard_url": "https://dashboard.example.com",
                "public_url": "https://dashboard.example.com",
            })
        self.assertEqual(response.status_code, 200)
        endpoints = self._forwarded(recorder)["endpoints"]
        urls = [route["relay"]["url"] for route in endpoints]
        self.assertIn("wss://dashboard.example.com/api/plugins/hermes-relay/transport", urls)
        self.assertIn("ws://192.168.1.50:8767", urls)
        self.assertNotIn("wss://dashboard.example.com:8767", urls)

    def test_dashboard_origin_and_public_route_flow_to_relay_mint(self) -> None:
        recorder = self._mint_recorder()
        with patch.object(plugin_api, "_relay_endpoint", recorder), patch(
            "plugin.pair.read_server_config",
            return_value={"enabled": False, "host": "127.0.0.1", "port": 8642, "tls": False},
        ), patch(
            "plugin.pair.read_relay_config",
            return_value={"host": "0.0.0.0", "port": 8767, "tls": False},
        ):
            response = self.client.post("/pairing", json={
                "mode": "public",
                "public_url": "https://public.example/base",
                "dashboard_url": "https://public.example/base/",
            })

        self.assertEqual(response.status_code, 200)
        forwarded = self._forwarded(recorder)
        self.assertEqual(forwarded["dashboard_url"], "https://public.example/base")
        self.assertFalse(forwarded.get("legacy_direct_relay", False))
        self.assertEqual(forwarded["endpoints"], [{
            "role": "public",
            "priority": 0,
            "recommended": False,
            "dashboard": {"url": "https://public.example/base"},
            "relay": {
                "url": "wss://public.example/base/api/plugins/hermes-relay/transport",
                "transport_hint": "wss",
            },
        }])

    def test_pinned_explicit_legacy_state_is_forwarded(self) -> None:
        self.client.put("/remote-access/public-url", json={
            "url": "https://legacy.example/relay",
            "legacy_direct_relay": True,
        })
        recorder = self._mint_recorder()
        with patch.object(plugin_api, "_relay_endpoint", recorder), patch(
            "plugin.pair.read_server_config",
            return_value={"enabled": False, "host": "127.0.0.1", "port": 8642, "tls": False},
        ), patch(
            "plugin.pair.read_relay_config",
            return_value={"host": "0.0.0.0", "port": 8767, "tls": False},
        ):
            response = self.client.post("/pairing", json={"mode": "public"})

        self.assertEqual(response.status_code, 200)
        forwarded = self._forwarded(recorder)
        self.assertTrue(forwarded["legacy_direct_relay"])
        roles = [candidate["role"] for candidate in forwarded["endpoints"]]
        self.assertEqual(roles, ["public_legacy", "legacy_direct"])
        self.assertEqual(
            forwarded["endpoints"][0]["relay"]["url"],
            "wss://legacy.example/relay",
        )

    def test_dashboard_pairing_rejects_plaintext_public_url_before_dispatch(self) -> None:
        """Renamed from ``..._rejects_plaintext_public_url_before_proxy``:
        the proxy is gone — rejection must happen before any relay dispatch
        (``/pairing/mint`` is never reached), not merely before a hop.
        """
        recorder = self._mint_recorder()
        with patch.object(plugin_api, "_relay_endpoint", recorder), patch(
            "plugin.pair.read_server_config",
            return_value={"enabled": False, "host": "127.0.0.1", "port": 8642, "tls": False},
        ), patch(
            "plugin.pair.read_relay_config",
            return_value={"host": "0.0.0.0", "port": 8767, "tls": False},
        ):
            response = self.client.post("/pairing", json={
                "mode": "public",
                "public_url": "http://public.example",
            })

        self.assertEqual(response.status_code, 400)
        self.assertIn("https", response.json()["detail"])
        self.assertEqual(recorder.calls, [])


# ---------------------------------------------------------------------------
# Remote Access tab — tailscale helper, public URL state, /probe
# ---------------------------------------------------------------------------


class RemoteAccessStateTests(PluginApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        # Redirect ``HERMES_HOME`` into a tmp dir so each test writes its
        # own relay-remote.json instead of touching the real one. We
        # monkey-patch ``_hermes_home`` rather than the env var so the
        # path the route resolves is identical to what the test
        # resolves.
        import tempfile

        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self._orig_hermes_home = plugin_api._hermes_home
        plugin_api._hermes_home = lambda: __import__("pathlib").Path(self._tmpdir.name)
        self.addCleanup(lambda: setattr(plugin_api, "_hermes_home", self._orig_hermes_home))

    def test_put_public_url_persists_then_get_reads(self) -> None:
        resp = self.client.put(
            "/remote-access/public-url",
            json={
                "url": "https://relay.example.com/legacy",
                "legacy_direct_relay": True,
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["url"], "https://relay.example.com/legacy")
        self.assertTrue(resp.json()["legacy_direct_relay"])

        resp = self.client.get("/remote-access/public-url")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["url"], "https://relay.example.com/legacy")
        self.assertTrue(resp.json()["legacy_direct_relay"])

    def test_put_public_url_clears_on_empty(self) -> None:
        self.client.put("/remote-access/public-url", json={"url": "https://a.example.com"})
        resp = self.client.put("/remote-access/public-url", json={"url": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.json()["url"])

        resp = self.client.get("/remote-access/public-url")
        self.assertEqual(resp.json()["url"], None)

    def test_put_public_url_rejects_bad_scheme(self) -> None:
        resp = self.client.put(
            "/remote-access/public-url", json={"url": "ftp://example.com"}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("http", resp.json()["detail"])

    def test_put_public_url_rejects_plaintext_even_for_private_hosts(self) -> None:
        for url in (
            "http://public.example",
            "http://192.168.1.20:9119",
            "http://100.64.0.20:9119",
        ):
            with self.subTest(url=url):
                response = self.client.put(
                    "/remote-access/public-url", json={"url": url}
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("https", response.json()["detail"])

    def test_put_public_url_rejects_non_string(self) -> None:
        resp = self.client.put("/remote-access/public-url", json={"url": 42})
        self.assertEqual(resp.status_code, 400)

    def test_put_public_url_rejects_credentials_and_non_boolean_legacy_flag(self) -> None:
        credentialed = self.client.put(
            "/remote-access/public-url", json={"url": "https://user:secret@example.com"}
        )
        self.assertEqual(credentialed.status_code, 400)
        invalid_flag = self.client.put(
            "/remote-access/public-url",
            json={"url": "https://example.com", "legacy_direct_relay": "true"},
        )
        self.assertEqual(invalid_flag.status_code, 400)
        implicit_legacy_path = self.client.put(
            "/remote-access/public-url", json={"url": "https://example.com/relay"}
        )
        self.assertEqual(implicit_legacy_path.status_code, 400)


class RemoteAccessProbeTests(PluginApiTestCase):
    def test_probe_returns_per_candidate_reachability(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            # Accept the /health suffix the route appends.
            if request.url.path == "/health" and request.url.host == "relay.example.com":
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(500, text="unexpected url")

        _install_mock_transport(self, handler)
        resp = self.client.post(
            "/remote-access/probe",
            json={"candidates": ["https://relay.example.com"]},
        )
        self.assertEqual(resp.status_code, 200)
        results = resp.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["reachable"])
        self.assertEqual(results[0]["status"], 200)

    def test_probe_captures_connect_error_per_entry(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        _install_mock_transport(self, handler)
        resp = self.client.post(
            "/remote-access/probe",
            json={"candidates": ["https://down.example.com"]},
        )
        self.assertEqual(resp.status_code, 200)
        results = resp.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["reachable"])
        self.assertIn("refused", results[0]["error"])

    def test_probe_rejects_non_array(self) -> None:
        resp = self.client.post(
            "/remote-access/probe", json={"candidates": "https://a.example.com"}
        )
        self.assertEqual(resp.status_code, 400)

    def test_structured_probe_uses_surface_specific_health_paths(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(200, json={"ok": True})

        _install_mock_transport(self, handler)
        candidates = [
            {"role": "public", "priority": 1, "surface": "dashboard", "url": "https://example.com/base"},
            {"role": "public", "priority": 1, "surface": "relay", "url": "wss://example.com/base/api/plugins/hermes-relay/transport"},
            {"role": "public", "priority": 1, "surface": "api", "url": "https://api.example.com"},
        ]
        response = self.client.post(
            "/remote-access/probe", json={"candidates": candidates}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen, [
            "https://example.com/base/api/health",
            "https://example.com/base/api/plugins/hermes-relay/transport/health",
            "https://api.example.com/health",
        ])
        for candidate, result in zip(candidates, response.json()["results"], strict=True):
            self.assertEqual(result["role"], candidate["role"])
            self.assertEqual(result["priority"], candidate["priority"])
            self.assertEqual(result["surface"], candidate["surface"])
            self.assertEqual(result["url"], candidate["url"])
            self.assertTrue(result["reachable"])

    def test_structured_probe_rejects_credentials_without_network_call(self) -> None:
        captured = _install_mock_transport(
            self, lambda request: (_ for _ in ()).throw(AssertionError(request.url))
        )
        response = self.client.post(
            "/remote-access/probe",
            json={"candidates": [{
                "role": "public",
                "priority": 0,
                "surface": "dashboard",
                "url": "https://user:secret@example.com",
            }]},
        )
        result = response.json()["results"][0]
        self.assertFalse(result["reachable"])
        self.assertIn("invalid", result["error"])
        self.assertEqual(captured, [])


class RemoteAccessStatusTests(PluginApiTestCase):
    def test_configured_but_failed_secure_link_is_not_reported_as_disabled(self) -> None:
        # The status route reads the relay's /health in-process; stub the
        # dispatch seam with the "configured but listener down" payload the
        # old suite fed through _proxy_get.
        recorder = _RelayDispatchRecorder(
            response=JSONResponse({"secure_link": {"enabled": True, "status": "unavailable"}})
        )
        with patch.object(plugin_api, "_relay_endpoint", recorder), patch.object(
            plugin_api, "_tailscale_status_dict", return_value={}
        ), patch.object(plugin_api, "_canonical_upstream_present", return_value=False):
            response = self.client.get("/remote-access/status")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(recorder.calls, [("GET", "/health")])
        self.assertEqual(response.json()["secure_link"]["state"], "unavailable")
        self.assertFalse(response.json()["secure_link"]["enabled"])

    def test_secure_link_preflight_dispatches_to_running_relay(self) -> None:
        """Reworked from ``test_secure_link_preflight_uses_running_relay_and_preserves_report``.

        The report must come from the relay's own read-only preflight
        (direct dispatch to GET /secure-link/preflight with the raw query
        untouched) — the proxy hop and its 15s read timeout are gone with
        the hop, so only the routing and query contract remains to assert.
        """
        report = {"schema_version": 1, "read_only": True, "state": "needs_attention", "checks": []}
        recorder = _RelayDispatchRecorder(response=JSONResponse(report))
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            response = self.client.get(
                "/remote-access/secure-link/preflight",
                params={"host": "relay.example", "port": "9443"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), report)
        self.assertEqual(recorder.calls, [("GET", "/secure-link/preflight")])
        self.assertEqual(recorder.last_request.query_params["host"], "relay.example")
        self.assertEqual(recorder.last_request.query_params["port"], "9443")

    def test_secure_link_preflight_is_forbidden_for_non_loopback_caller(self) -> None:
        # Real dispatch: handle_secure_link_preflight's loopback gate is the
        # new 403 surface in front of the relay's preflight report.
        response = self.client.get("/remote-access/secure-link/preflight")
        self.assertEqual(response.status_code, 403)
        self.assertIn("loopback only", response.json()["detail"])

    def test_status_surfaces_tailscale_dict_and_public_pin(self) -> None:
        # Monkey-patch the tailscale helper so the test doesn't shell out.
        from plugin.relay import tailscale as ts_mod

        orig_status = ts_mod.status
        orig_canonical = ts_mod.canonical_upstream_present
        ts_mod.status = lambda: {
            "available": True,
            "hostname": "hermes.tail1234.ts.net",
            "tailscale_ip": "100.64.0.1",
            "serve_ports": [8767],
        }
        ts_mod.canonical_upstream_present = lambda: False
        self.addCleanup(lambda: setattr(ts_mod, "status", orig_status))
        self.addCleanup(lambda: setattr(ts_mod, "canonical_upstream_present", orig_canonical))

        # Direct dispatch to relay GET /health (previously asserted against
        # the httpx hop's URL — now recorded at the in-process seam).
        recorder = _RelayDispatchRecorder(response=JSONResponse({"status": "ok"}))
        with patch.object(plugin_api, "_relay_endpoint", recorder):
            resp = self.client.get("/remote-access/status")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(recorder.calls, [("GET", "/health")])
        body = resp.json()
        self.assertEqual(body["tailscale"]["hostname"], "hermes.tail1234.ts.net")
        self.assertTrue(body["tailscale"]["legacy_8767_active"])
        self.assertFalse(body["tailscale"]["dashboard_9119_active"])
        self.assertIsNone(body["public"]["url"])
        self.assertFalse(body["upstream_canonical"])
        self.assertFalse(body["secure_link"]["enabled"])

    def test_status_surfaces_secure_link_without_exposing_pin(self) -> None:
        from plugin.relay import tailscale as ts_mod

        # Relay /health advertises the Secure Link candidate; the pin
        # material must never surface in the dashboard payload.
        health = JSONResponse({
            "status": "ok",
            "secure_proxy": {
                "role": "plugin_proxy",
                "recommended": True,
                "security": "pinned_tls",
                "proxy": {
                    "url": "https://relay.example:9443",
                    "pin_sha256": "sha256/secret-pin-material",
                    "surfaces": ["relay", "api", "dashboard"],
                },
            },
        })
        recorder = _RelayDispatchRecorder(response=health)
        with patch.object(plugin_api, "_relay_endpoint", recorder), patch.object(
            ts_mod, "status", return_value=None
        ), patch.object(ts_mod, "canonical_upstream_present", return_value=False):
            resp = self.client.get("/remote-access/status")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(recorder.calls, [("GET", "/health")])
        secure_link = resp.json()["secure_link"]
        self.assertTrue(secure_link["enabled"])
        self.assertEqual(secure_link["url"], "https://relay.example:9443")
        self.assertEqual(secure_link["surfaces"], ["relay", "api", "dashboard"])
        self.assertNotIn("pin_sha256", secure_link)


class RemoteAccessTailscaleActionTests(PluginApiTestCase):
    def test_recommended_setup_enables_full_tailscale_stack(self) -> None:
        from plugin.relay import tailscale as ts_mod

        with patch.object(ts_mod, "enable_stack", return_value={"ok": True, "commands": ["relay", "api"]}) as enable_stack:
            resp = self.client.post("/remote-access/tailscale/enable", json={"stack": True})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        enable_stack.assert_called_once_with()

    def test_enable_allows_only_supported_tailscale_ports(self) -> None:
        from plugin.relay import tailscale as ts_mod

        with patch.object(ts_mod, "enable", side_effect=lambda port: {"ok": True, "port": port}):
            for port in (443, 10443, 9119, 8767, 8642):
                with self.subTest(port=port):
                    resp = self.client.post(
                        "/remote-access/tailscale/enable", json={"port": port}
                    )
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.json()["port"], port)

    def test_enable_rejects_arbitrary_localhost_port_without_calling_helper(self) -> None:
        from plugin.relay import tailscale as ts_mod

        with patch.object(ts_mod, "enable") as mock_enable:
            resp = self.client.post(
                "/remote-access/tailscale/enable", json={"port": 22}
            )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("8767", resp.json()["detail"])
        mock_enable.assert_not_called()

    def test_disable_allows_explicit_migration_listener_cleanup(self) -> None:
        from plugin.relay import tailscale as ts_mod

        with patch.object(
            ts_mod, "disable", side_effect=lambda port: {"ok": True, "port": port}
        ) as mock_disable:
            resp = self.client.post(
                "/remote-access/tailscale/disable", json={"port": 443}
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["port"], 443)
        mock_disable.assert_called_once_with(port=443)

    def test_disable_rejects_arbitrary_or_boolean_port(self) -> None:
        from plugin.relay import tailscale as ts_mod

        with patch.object(ts_mod, "disable") as mock_disable:
            for port in (8000, True):
                with self.subTest(port=port):
                    resp = self.client.post(
                        "/remote-access/tailscale/disable", json={"port": port}
                    )
                    self.assertEqual(resp.status_code, 400)
        mock_disable.assert_not_called()


class PhoneConfigTests(PluginApiTestCase):
    """``GET /phone/config`` reflects the phone adapter's env resolution.

    No relay round-trip — the route reads process env directly, so these are
    hermetic with no MockTransport.
    """

    _ENV_KEYS = ("PHONE_ENABLED", "PHONE_HOME_CHANNEL", "PHONE_HOME_CHANNEL_NAME")

    def setUp(self) -> None:
        super().setUp()
        import os

        self._saved = {k: os.environ.get(k) for k in self._ENV_KEYS}
        for k in self._ENV_KEYS:
            os.environ.pop(k, None)

    def tearDown(self) -> None:
        import os

        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_disabled_defaults(self) -> None:
        resp = self.client.get("/phone/config")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertFalse(body["enabled"])
        self.assertEqual(body["home_channel_id"], "phone")
        self.assertEqual(body["home_channel_name"], "Phone")
        self.assertEqual(body["name_env_key"], "PHONE_HOME_CHANNEL_NAME")

    def test_enabled_custom_name(self) -> None:
        import os

        os.environ["PHONE_ENABLED"] = "1"
        os.environ["PHONE_HOME_CHANNEL_NAME"] = "Pixel 9"
        body = self.client.get("/phone/config").json()
        self.assertTrue(body["enabled"])
        self.assertEqual(body["home_channel_name"], "Pixel 9")
        self.assertEqual(body["home_channel_id"], "phone")


class UpdateCheckTests(PluginApiTestCase):
    """``GET /update-check`` compares installed vs latest GitHub plugin release."""

    def setUp(self) -> None:
        super().setUp()
        # Reset the module cache so every test triggers a (mocked) fetch.
        plugin_api._UPDATE_CACHE.update(latest=None, fetched_at=0.0, error=None)

    def test_update_available(self) -> None:
        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[{"tag_name": "server-v99.0.0"}])

        _install_mock_transport(self, handler)
        body = self.client.get("/update-check").json()
        self.assertTrue(body["update_available"])
        self.assertEqual(body["latest"], "99.0.0")
        self.assertIn("hermes", body["update_command"])

    def test_up_to_date(self) -> None:
        from plugin import update_check

        cur = update_check.current_version()

        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[{"tag_name": f"server-v{cur}"}])

        _install_mock_transport(self, handler)
        body = self.client.get("/update-check").json()
        self.assertFalse(body["update_available"])
        self.assertEqual(body["latest"], cur)

    def test_github_error_degrades_softly(self) -> None:
        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="nope")

        _install_mock_transport(self, handler)
        body = self.client.get("/update-check").json()
        self.assertFalse(body["update_available"])
        self.assertIsNotNone(body["error"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

"""In-process RelayCore coverage — the primary (Option A) dispatch lane.

The audit gap this file closes: ``plugin/tests`` historically exercised only
the retired HTTP-ingress fallback, because ``current_core()`` was ``None`` in
the test process — so the primary in-process lane (device control, chat, and
the in-process-first consumers) had no direct coverage. The dashboard suites
(``plugin/dashboard/test_plugin_api.py``, ``test_upstream_ws_guards.py``)
already pin a hermetic core for the transport-socket auth/close contract;
this module reuses that lifecycle and pushes further down the S24
device-control path:

* **Hermetic core** — temp ``HERMES_HOME``, in-memory sessions
  (``session_persistence_path=None``), one dedicated blocking portal that
  owns ``ensure_started``/``shutdown`` so background loops never live on a
  per-test loop (cross-loop shutdown raises ``RuntimeError``), and a
  teardown that resets the singleton back to ``None`` so the fallback-only
  suites keep their assumptions.
* **S24 device lane, end-to-end over the real in-process socket**:
  ``routes.transport_ws`` → ``system/auth`` (device declared at the auth
  seam) → ``chat`` envelope (``device_bridge.note_connection`` + tool-task
  binding through the live read loop) → ``android_tool`` / ``desktop_tool``
  route-first dispatch → ``device.authorize`` / ``device.exec`` /
  ``device.release`` frames written through ``_RelayConnection.post_frame``
  → ``device.response`` envelopes resolved by ``routes._on_message`` →
  ``device_channel.resolve_response`` → the tool result. A worker thread
  plays the gateway tool worker (``device_channel.send`` blocks its caller),
  and an HTTP tripwire proves the legacy fallback never fires.
* **``device_channel`` wire contract** against fake client connections:
  method gates, timeout → exactly one ``device.cancel``, bystander
  connections rejected, connection-close drain.
* **One consumer proof**: ``plugin/slash.py``'s in-process-first
  subcommands talking to the live core with ``urlopen`` tripwired shut.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import unittest
from typing import Any, Callable, Optional
from unittest.mock import AsyncMock, patch

from anyio.from_thread import start_blocking_portal
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plugin import slash
from plugin.relay import device_bridge, device_channel
from plugin.relay.config import RelayConfig
from plugin.relay.core import current_core, get_core, reset_core_for_tests
from plugin.relay.routes import router as _routes_router
from plugin.tools import android_tool, desktop_tool

#: The relay router mounted at the plugin ingress by dashboard/plugin_api.
relay_router: Any = _routes_router

# ---------------------------------------------------------------------------
# Module lifecycle: hermetic env + RelayCore pinned to one owning portal
# (same approach as plugin/dashboard/test_plugin_api._start_core_lifecycle)
# ---------------------------------------------------------------------------

_PORTAL_CM: Any = None
_PORTAL: Any = None
_HERMES_HOME_ENV: Any = None
_TMP_HOME: Any = None


def _start_core_lifecycle() -> None:
    """Pin the process-global RelayCore with an isolated config.

    * ``HERMES_HOME`` redirects into a temp dir — profile/state reads never
      touch the operator's home;
    * ``session_persistence_path=None`` keeps sessions in memory (the
      default config would persist them into ``~/.hermes``);
    * ``ensure_started()`` runs on one dedicated portal, so its background
      tasks live on a loop that outlives every per-test TestClient and can
      be shut down cleanly afterwards (a foreign loop raises
      ``RuntimeError: Event loop is closed`` when gathering them).
    """
    global _PORTAL_CM, _PORTAL, _HERMES_HOME_ENV, _TMP_HOME
    _TMP_HOME = tempfile.TemporaryDirectory(prefix="hermes-relay-inproc-tests-")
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
    # The fallback-only suites that run after this module (e.g.
    # test_slash's ingress-fallback test) assume no core exists.
    assert current_core() is None, "hermetic core leaked past tearDownModule"


# ---------------------------------------------------------------------------
# Shared scaffolding
# ---------------------------------------------------------------------------

_PREFIX = "/api/plugins/hermes-relay"
_WS_PATH = _PREFIX + "/transport/ws"
_PAIRING_CODE = "ABC123"

#: The device descriptor a relay client declares at ``system/auth`` (extra
#: keys are refused — the declaration is fail-closed).
_DESCRIPTOR = {
    "device_id": "hermetic-pc-01",
    "mode": "always",
    "os": "linux",
    "hostname": "hermetic-host",
}


def _wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class _ToolWorker:
    """Run one blocking tool dispatch on a worker thread.

    ``device_channel.send`` blocks its caller exactly like the gateway's
    tool/gateway worker threads; the test thread plays the client side of
    the socket instead.
    """

    def __init__(self, fn: Callable[[], Any]) -> None:
        self.box: dict[str, Any] = {}
        self.done = threading.Event()
        self.thread = threading.Thread(
            target=self._run, args=(fn,), daemon=True, name="s24-tool-worker"
        )
        self.thread.start()

    def _run(self, fn: Callable[[], Any]) -> None:
        try:
            self.box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 — surfaced by the assertions
            self.box["error"] = exc
        finally:
            self.done.set()

    def finish(self, testcase: unittest.TestCase, timeout: float = 10.0) -> dict:
        """Wait (bounded) for the call to end; cancel stragglers, then fail."""
        if not self.done.wait(timeout):
            device_channel.cancel(reason="test join timeout")
            self.done.wait(5.0)
            testcase.fail(f"tool call did not finish within {timeout}s")
        return self.box


class _FakeDeviceConnection:
    """In-memory client connection for the device-channel wire tests.

    Records every frame; optionally answers inline (the real adapter
    marshals the write onto its own loop and returns — an answer settling
    while the frame is still being written is legal).
    """

    def __init__(self, auto_answer: Optional[Callable[[dict], Optional[dict]]] = None) -> None:
        self.closed = False
        self.user_device: Optional[dict] = None
        self.frames: list[dict] = []
        self._auto_answer = auto_answer
        self._lock = threading.Lock()

    def post_frame(self, frame: dict) -> Any:
        with self._lock:
            self.frames.append(frame)
        if self._auto_answer is not None:
            response = self._auto_answer(frame)
            if response is not None:
                device_channel.resolve_response(self, response)
        return None

    @property
    def request_ids(self) -> list[str]:
        with self._lock:
            return [
                f["id"]
                for f in self.frames
                if f.get("type") == "device.request"
            ]


# ---------------------------------------------------------------------------
# Hermetic core sanity
# ---------------------------------------------------------------------------


class HermeticCoreTests(unittest.TestCase):
    """The pinned core is live, in-memory, and owned by one portal loop."""

    def test_core_is_live_started_and_pinned_to_the_owning_portal(self) -> None:
        core = get_core()
        self.assertIs(current_core(), core)
        self.assertIsNone(
            core.config.session_persistence_path,
            "sessions must stay in-memory or the host ~/.hermes is polluted",
        )
        self.assertEqual(os.environ.get("HERMES_HOME"), _TMP_HOME.name)
        self.assertEqual(core.client_count, 0)

        async def _portal_state() -> tuple[list[str], bool]:
            import asyncio

            loop = asyncio.get_running_loop()
            tasks = core._supervisor._tasks
            return (
                core._supervisor.task_names(),
                all(task.get_loop() is loop for task in tasks.values()),
            )

        names, on_owning_loop = _PORTAL.call(_portal_state)
        self.assertIn("profile-rescan-loop", names)
        self.assertIn("media-cleanup-loop", names)
        self.assertTrue(
            on_owning_loop,
            "background loops must live on the owning portal's loop "
            "(a foreign loop raises RuntimeError at shutdown)",
        )


# ---------------------------------------------------------------------------
# S24: device-control lane over the real in-process transport socket
# ---------------------------------------------------------------------------


class _TransportLaneTestCase(unittest.TestCase):
    """Base: one authenticated ``transport_ws`` connection per test, with the
    chat handler spied (the note seam runs for real; only the outbound HTTP
    stream is stubbed out)."""

    def setUp(self) -> None:
        self.core = get_core()
        self.assertIs(current_core(), self.core, "lane requires the live in-process core")
        self._sids: list[str] = []
        self._finished = threading.Event()
        self._session_token: Optional[str] = None
        self.chat_spy = AsyncMock(name="chat.handle")
        patcher = patch.object(self.core.chat, "handle", new=self.chat_spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._teardown_lane)

    # ── teardown ──────────────────────────────────────────────────────
    def _teardown_lane(self) -> None:
        # Runs LAST (added first): stand the watchdog down, unblock anything
        # a failed test left waiting, then drop every piece of state this
        # module borrowed from process-global tables.
        self._finished.set()
        device_channel.cancel(reason="in-process lane test teardown")
        deadline = time.monotonic() + 3.0
        while self.core.client_count and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(
            self.core.client_count,
            0,
            "transport_ws disconnect cleanup must deregister the client",
        )
        for sid in self._sids:
            device_bridge.release_session(sid)
        device_bridge.reset_for_tests()
        device_channel.reset_for_tests()

    # ── HTTP tripwires ────────────────────────────────────────────────
    def _trip_http_hops(self) -> None:
        """Fail the test if the legacy HTTP fallback is ever reached."""
        for target in ("get", "post"):
            trip = patch.object(
                android_tool.requests,
                target,
                side_effect=AssertionError(
                    f"unexpected HTTP {target.upper()}: the in-process lane "
                    "must not fall back to the relay's HTTP ingress"
                ),
            )
            trip.start()
            self.addCleanup(trip.stop)

    # ── the lane ──────────────────────────────────────────────────────
    def _open_lane(self, device: Optional[dict] = None) -> Any:
        """Authenticated ``transport_ws`` socket registered on the core."""
        app = FastAPI()
        app.include_router(relay_router, prefix=_PREFIX)
        client = TestClient(app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)

        self.assertTrue(
            self.core.pairing.register_code(_PAIRING_CODE),
            "pairing code must register on the hermetic core",
        )
        ws_cm = client.websocket_connect(_WS_PATH)
        socket = ws_cm.__enter__()
        self.addCleanup(ws_cm.__exit__, None, None, None)
        self._start_watchdog(socket)

        payload: dict[str, Any] = {
            "device_name": "Hermetic Relay Client",
            "device_id": "hermetic-client-1",
            "pairing_code": _PAIRING_CODE,
        }
        if device is not None:
            payload["device"] = dict(device)
        socket.send_json(
            {"channel": "system", "type": "auth", "id": "auth-1", "payload": payload}
        )
        welcome = socket.receive_json()
        self.assertEqual(
            welcome.get("type"), "auth.ok", f"authentication failed: {welcome!r}"
        )
        self._session_token = welcome["payload"]["session_token"]
        self.assertTrue(
            _wait_until(lambda: self.core.client_count >= 1, timeout=3.0),
            "transport_ws must register the connection on RelayCore",
        )
        return socket

    def _start_watchdog(self, socket: Any) -> None:
        """Fail bounded: a pathological receive unblocks (cancel + close)
        instead of hanging the suite forever."""

        def _fire() -> None:
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline and not self._finished.is_set():
                time.sleep(0.2)
            if self._finished.is_set():
                return
            device_channel.cancel(reason="in-process lane test watchdog")
            try:
                socket.close()
            except Exception:  # noqa: BLE001 — already closing
                pass

        threading.Thread(target=_fire, daemon=True, name="s24-watchdog").start()

    def _note_session(self, socket: Any, sid: str) -> Any:
        """Feed a real chat envelope through the live read loop — the route
        table is driven by ``routes._on_message`` calling
        ``device_bridge.note_connection`` — and return the connection."""
        self._sids.append(sid)
        socket.send_json(
            {
                "channel": "chat",
                "type": "message",
                "id": "chat-1",
                "payload": {"session_id": sid, "text": "in-process lane probe"},
            }
        )
        self.assertTrue(
            _wait_until(lambda: self.chat_spy.called, timeout=5.0),
            "chat envelope never reached the in-process dispatcher",
        )
        conn = self.chat_spy.call_args.args[0]
        # The auth seam wrote this connection's capability slot on the core
        # before auth.ok; the read loop routed the chat envelope to it.
        assert conn is not None
        self.assertIn(conn, self.core._client_capabilities)
        self.assertEqual(self.core._clients.get(conn), self._session_token)
        return conn

    # ── device-frame pump ─────────────────────────────────────────────
    @staticmethod
    def _device_response(rid: str, result: dict) -> dict:
        return {
            "channel": "device",
            "type": "device.response",
            "id": rid,
            "payload": {"id": rid, "result": result},
        }

    def _await_tool_frame(self, socket: Any, worker: _ToolWorker, what: str) -> dict:
        """Receive the next ``device.request``, failing fast when the tool
        call ended before it (refusal/error envelopes never reach the app)."""
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            pending = device_channel.open_request_count()
            if worker.done.is_set() and pending == 0:
                self.fail(f"tool call finished before {what}: {worker.box!r}")
            if pending > 0:
                break
            time.sleep(0.02)
        else:
            self.fail(f"no pending device request before {what}: {worker.box!r}")
        frame = socket.receive_json()
        self.assertEqual(frame.get("channel"), "device", frame)
        self.assertEqual(frame.get("type"), "device.request", frame)
        self.assertTrue(str(frame.get("id", "")).startswith("drq-"), frame)
        return frame


class DeviceControlLaneTests(_TransportLaneTestCase):
    """S24: android/desktop route-first dispatch → device_bridge →
    device_channel → RelayCore, in-process, no HTTP anywhere."""

    def test_android_tap_round_trip_through_the_inprocess_lane(self) -> None:
        from tools.user_device.binding import route_for_task

        self._trip_http_hops()
        sid = "s24-android-1"
        socket = self._open_lane(device=_DESCRIPTOR)
        conn = self._note_session(socket, sid)

        # Route table: declared at auth, noted by the chat envelope, bound
        # to the session's tool-task key — all through production seams.
        route = device_bridge.session_route(sid)
        self.assertIsInstance(route, device_bridge.RelayDeviceRoute)
        assert route is not None
        self.assertIs(route_for_task(sid), route, "note_connection must bind the task key")
        self.assertTrue(route.connected())
        self.assertIs(route.transport, conn, "route must pin the declaring connection")
        self.assertEqual(conn.user_device["device_id"], _DESCRIPTOR["device_id"])

        worker = _ToolWorker(
            lambda: android_tool._HANDLERS["android_tap"](
                {"x": 100, "y": 200}, session_id=sid, task_id=sid
            )
        )

        # device.authorize — the consent-card request, pinned to our socket.
        authorize = self._await_tool_frame(socket, worker, "device.authorize")
        ap = authorize["payload"]
        self.assertEqual(ap["method"], "device.authorize")
        self.assertEqual(ap["params"]["session_id"], sid)
        self.assertEqual(ap["params"]["device_id"], _DESCRIPTOR["device_id"])
        self.assertEqual(ap["params"]["tool"], "android_tap")
        self.assertEqual(ap["params"]["summary"], "Use android_tap")
        socket.send_json(
            self._device_response(
                ap["id"], {"grant": "grant-s24-android", "scope": "session"}
            )
        )

        # device.exec — the action travels as one pinned bridge action.
        exec_frame = self._await_tool_frame(socket, worker, "device.exec")
        ep = exec_frame["payload"]
        self.assertEqual(ep["method"], "device.exec")
        self.assertEqual(ep["id"], exec_frame["id"])
        self.assertEqual(ep["params"]["session_id"], sid)
        self.assertEqual(ep["params"]["grant"], "grant-s24-android")
        self.assertEqual(ep["params"]["tool"], "android_bridge")
        self.assertEqual(
            ep["params"]["args"],
            {
                "tool": "android_tap",
                "method": "POST",
                "path": "/tap",
                "body": {"x": 100, "y": 200},
            },
        )
        self.assertIsInstance(ep["params"]["exec_id"], str)
        self.assertGreaterEqual(ep["params"]["timeout_s"], 1)
        socket.send_json(
            self._device_response(
                exec_frame["id"],
                {"result": {"success": True, "message": "Tapped (100, 200)"}},
            )
        )

        # Response resolved in-process → the tool call returns to the caller.
        box = worker.finish(self)
        self.assertNotIn("error", box, box)
        self.assertEqual(
            json.loads(box["result"]),
            {"success": True, "message": "Tapped (100, 200)"},
        )
        # Session-scope grant: kept on the route, no device.release traffic.
        self.assertEqual(device_channel.open_request_count(), 0)

    def test_desktop_read_file_dispatch_releases_a_once_grant(self) -> None:
        self._trip_http_hops()
        sid = "s24-desktop-1"
        socket = self._open_lane(device=_DESCRIPTOR)
        self._note_session(socket, sid)
        route = device_bridge.session_route(sid)
        self.assertIsNotNone(route)

        worker = _ToolWorker(
            lambda: desktop_tool._HANDLERS["desktop_read_file"](
                {"path": "/etc/hostname"}, session_id=sid, task_id=sid
            )
        )

        authorize = self._await_tool_frame(socket, worker, "device.authorize")
        ap = authorize["payload"]
        self.assertEqual(ap["method"], "device.authorize")
        self.assertEqual(ap["params"]["tool"], "desktop_read_file")
        # A grant without scope=session is a once-grant: released on exit.
        socket.send_json(self._device_response(ap["id"], {"grant": "grant-s24-desktop"}))

        exec_frame = self._await_tool_frame(socket, worker, "device.exec")
        ep = exec_frame["payload"]
        self.assertEqual(ep["method"], "device.exec")
        self.assertEqual(ep["params"]["tool"], "desktop_read_file")
        self.assertEqual(ep["params"]["grant"], "grant-s24-desktop")
        self.assertEqual(
            ep["params"]["args"],
            {"path": "/etc/hostname", "max_bytes": 1_000_000},
        )
        socket.send_json(
            self._device_response(
                exec_frame["id"], {"result": {"content": "hermetic-host-file\n"}}
            )
        )

        release = self._await_tool_frame(socket, worker, "device.release")
        rp = release["payload"]
        self.assertEqual(rp["method"], "device.release")
        self.assertEqual(rp["params"]["grant"], "grant-s24-desktop")
        self.assertEqual(rp["params"]["session_id"], sid)
        socket.send_json(self._device_response(release["id"], {"result": {}}))

        box = worker.finish(self)
        self.assertNotIn("error", box, box)
        self.assertEqual(box["result"], "hermetic-host-file\n")
        self.assertEqual(device_channel.open_request_count(), 0)

    def test_withdrawn_device_refuses_user_dispatch_before_the_channel(self) -> None:
        self._trip_http_hops()
        sid = "s24-withdrawn-1"
        socket = self._open_lane(device=_DESCRIPTOR)
        self._note_session(socket, sid)

        # Withdraw through the real post-auth capabilities seam.
        socket.send_json(
            {
                "channel": "system",
                "type": "capabilities",
                "id": "cap-1",
                "payload": {"device": None},
            }
        )
        ack = socket.receive_json()
        self.assertEqual(ack.get("type"), "capabilities.applied", ack)
        self.assertEqual(ack.get("id"), "cap-1")
        self.assertEqual(ack.get("payload"), {"device_declared": False})

        route = device_bridge.session_route(sid)
        self.assertIsNotNone(route, "a withdrawn route stays sticky")
        assert route is not None
        self.assertTrue(route.withdrawn)

        worker = _ToolWorker(
            lambda: android_tool._HANDLERS["android_tap"](
                {"x": 1, "y": 2, "device": "user"}, session_id=sid, task_id=sid
            )
        )
        deadline = time.monotonic() + 10.0
        while not worker.done.is_set() and time.monotonic() < deadline:
            if device_channel.open_request_count() > 0:
                device_channel.cancel(reason="withdrawn route must not dispatch")
                self.fail("a device request was sent although the route is withdrawn")
            time.sleep(0.02)
        box = worker.finish(self)
        self.assertNotIn("error", box, box)
        result = json.loads(box["result"])
        self.assertIn("turned off Execution", result.get("error", ""), result)
        self.assertEqual(device_channel.open_request_count(), 0)


# ---------------------------------------------------------------------------
# device_channel wire contract (fake client connections)
# ---------------------------------------------------------------------------


class DeviceChannelContractTests(unittest.TestCase):
    """The pinned-request registry's contract: gates, timeouts, pinning."""

    def setUp(self) -> None:
        device_channel.reset_for_tests()
        self.addCleanup(device_channel.reset_for_tests)

    @staticmethod
    def _wait_for_requests(conn: _FakeDeviceConnection, count: int = 1) -> None:
        assert _wait_until(lambda: len(conn.request_ids) >= count, timeout=2.0), (
            f"expected {count} device.request frame(s), saw {conn.frames!r}"
        )

    def test_device_method_set_and_argument_gates(self) -> None:
        self.assertEqual(
            device_channel.DEVICE_METHODS,
            frozenset({"device.authorize", "device.exec", "device.release"}),
        )
        conn = _FakeDeviceConnection()
        with self.assertRaises(ValueError):
            device_channel.send(
                "device.nope", "s24-gate", {}, timeout=0, transport=conn
            )
        with self.assertRaises(ValueError):
            device_channel.send(
                "device.exec", "s24-gate", {}, timeout=0, transport=None
            )
        with self.assertRaises(ValueError):
            device_channel.send(
                "device.exec", "s24-gate", {}, timeout=-1, transport=conn
            )
        # Every gate fires before anything is published or written.
        self.assertEqual(conn.frames, [])
        self.assertEqual(device_channel.open_request_count(), 0)

    def test_timeout_emits_exactly_one_cancel(self) -> None:
        conn = _FakeDeviceConnection()
        result = device_channel.send(
            "device.exec",
            "s24-timeout-1",
            {"device_id": "hermetic-pc-01"},
            timeout=0.4,
            transport=conn,
        )
        self.assertIsNone(result)
        self.assertEqual(device_channel.open_request_count(), 0)
        self.assertEqual(
            [f["type"] for f in conn.frames],
            ["device.request", "device.cancel"],
            "a timeout must emit exactly one device.cancel after the request",
        )
        self.assertEqual(conn.frames[1]["id"], conn.frames[0]["id"])
        self.assertEqual(conn.frames[1]["payload"]["reason"], "timeout")
        self.assertEqual(conn.frames[1]["payload"]["method"], "device.exec")

    def test_only_the_pinned_connection_may_settle(self) -> None:
        pinned = _FakeDeviceConnection()
        bystander = _FakeDeviceConnection()
        worker = _ToolWorker(
            lambda: device_channel.send(
                "device.exec",
                "s24-bystander-1",
                {"device_id": "hermetic-pc-01"},
                timeout=5.0,
                transport=pinned,
            )
        )
        self._wait_for_requests(pinned)
        rid = pinned.request_ids[0]

        # A different socket's answer is dropped; the request stays open.
        self.assertFalse(
            device_channel.resolve_response(
                bystander, {"payload": {"id": rid, "result": {"who": "bystander"}}}
            )
        )
        self.assertEqual(device_channel.open_request_count(), 1)
        self.assertFalse(worker.done.is_set())

        # The pinned socket settles it.
        self.assertTrue(
            device_channel.resolve_response(
                pinned, {"payload": {"id": rid, "result": {"who": "pinned"}}}
            )
        )
        box = worker.finish(self)
        self.assertNotIn("error", box, box)
        self.assertEqual(box["result"], {"who": "pinned"})
        self.assertEqual(device_channel.open_request_count(), 0)

    def test_connection_closed_cancels_the_pinned_request(self) -> None:
        conn = _FakeDeviceConnection()
        worker = _ToolWorker(
            lambda: device_channel.send(
                "device.authorize",
                "s24-closed-1",
                {"device_id": "hermetic-pc-01"},
                timeout=5.0,
                transport=conn,
            )
        )
        self._wait_for_requests(conn)
        self.assertEqual(device_channel.connection_closed(conn), 1)
        box = worker.finish(self)
        self.assertNotIn("error", box, box)
        self.assertIsNone(box["result"], "a cancelled wait returns None")
        cancels = [f for f in conn.frames if f["type"] == "device.cancel"]
        self.assertEqual(len(cancels), 1)
        self.assertEqual(cancels[0]["id"], conn.request_ids[0])
        self.assertEqual(cancels[0]["payload"]["reason"], "disconnected")
        self.assertEqual(device_channel.open_request_count(), 0)

    def test_user_selector_without_a_route_refuses_without_channel_traffic(self) -> None:
        # ``device`` is a model-owned tool arg (inside args), never executor
        # context — that split is what keeps identity model-unownable.
        result = json.loads(
            android_tool._HANDLERS["android_tap"](
                {"x": 1, "y": 2, "device": "user"},
                session_id="s24-unnoted",
                task_id="s24-unnoted",
            )
        )
        self.assertIn('device="user" is not available', result.get("error", ""), result)
        self.assertEqual(device_channel.open_request_count(), 0)


# ---------------------------------------------------------------------------
# Consumer proof: plugin/slash.py's in-process-first lane
# ---------------------------------------------------------------------------


class SlashInProcessConsumerTests(unittest.TestCase):
    """One consumer end-to-end against the live core, HTTP fallback tripped."""

    def setUp(self) -> None:
        self.core = get_core()
        self.assertIs(current_core(), self.core)
        self.assertIs(
            slash._relay_core(), self.core, "slash must resolve the live core"
        )
        self.urlopen = patch(
            "plugin.slash.urllib.request.urlopen",
            side_effect=AssertionError(
                "HTTP fallback taken while the relay core is live in-process"
            ),
        )
        self.urlopen_mock = self.urlopen.start()
        self.addCleanup(self.urlopen.stop)

    def test_pair_mints_into_the_live_pairing_manager(self) -> None:
        reply = slash.relay_slash_handler("pair")
        self.assertIn("Pairing code:", reply)
        match = re.search(r"Pairing code: ([A-Z0-9]{6})", reply)
        self.assertIsNotNone(match, reply)
        assert match is not None
        self.assertTrue(self.core.pairing.validate_code(match.group(1)))
        self.urlopen_mock.assert_not_called()

    def test_status_reads_the_live_bridge_handler(self) -> None:
        reply = slash.relay_slash_handler("status")
        self.assertIn("Relay is up", reply)
        self.assertIn("no phone is connected", reply)
        self.urlopen_mock.assert_not_called()

    def test_devices_and_revoke_go_through_the_session_store(self) -> None:
        session = self.core.sessions.create_session("Hermetic Phone", "hermetic-phone-1")
        token = session.token
        try:
            listing = slash.relay_slash_handler("devices")
            self.assertIn("Hermetic Phone", listing)
            self.assertIn(token[:8], listing)
            self.assertNotIn(token, listing, "only token prefixes may be shown")

            revoked = slash.relay_slash_handler(f"revoke {token[:8]}")
            self.assertIn("Revoked paired device", revoked)
            self.assertEqual(self.core.sessions.find_by_prefix(token[:8]), [])
        finally:
            self.core.sessions.revoke_session(token)
        self.urlopen_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()

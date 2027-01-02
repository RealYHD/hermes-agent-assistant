"""RelayCore — the relay's process state, extracted from ``server.py`` without aiohttp.

Option A runs the relay IN-PROCESS inside the webapp/gateway process: the
standalone ``:8767`` aiohttp listener and its ``httpx`` hop go away, and this
class becomes the single owner of everything ``RelayServer`` used to hold —
``PairingManager`` / ``SessionManager`` / ``RateLimiter`` / ``MediaRegistry``,
the voice handlers and the channel handlers — plus the router-facing client
maps. It never opens a socket: construction is lazy (first :func:`get_core`),
background loops are owned by an explicit task supervisor, and teardown is
:meth:`RelayCore.shutdown`, which the plugin-disable path must await (the host
has no plugin lifespan hook and uvicorn does not cancel router-started tasks).

Differences from ``RelayServer`` (kept deliberately):

* No aiohttp application, no ``web.AppRunner`` and no Secure Link TLS-facade
  listener: in-process there is no second listener to run, so
  ``secure_proxy_candidate`` stays ``None`` and ``/health`` reports the facade
  as unavailable while configured. The broker gate keeps its diagnostics.
* Long-lived tasks (profile rescan, media cleanup) run under
  :class:`TaskSupervisor` instead of ``app.on_startup``/``on_cleanup``.

The process-global singleton is stored as an attribute of the stable
``_hermes_relay_plugin_pkg`` module alias (the same alias
``plugin/dashboard/plugin_api.py`` synthesizes), so a
``web_server_plugin_remount`` hot-remount — which re-imports sibling modules —
still finds the same core object. Module reloads of this file do not duplicate
state; sibling code is known not to hot-reload (pre-existing caveat).

Sessions persist exactly as before: ``RelayConfig.from_env`` anchors
``session_persistence_path`` to ``<config dir>/hermes-relay-sessions.json``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sys
import time
import types
import uuid
from pathlib import Path
from typing import Any, Optional

from .config import RelayConfig

logger = logging.getLogger("hermes_relay.core")

_PLUGIN_PKG_ALIAS = "_hermes_relay_plugin_pkg"
_SINGLETON_ATTR = "hermes_relay_core"

#: Interval for the profile-rescan loop (same cadence as the coordinator
#: spec server.py used): low enough that an operator editing config.yaml or
#: dropping a SKILL.md is reflected quickly, high enough to stay cheap.
_PROFILE_RESCAN_INTERVAL_SECONDS = 30.0
_MEDIA_CLEANUP_INTERVAL_SECONDS = 300.0


class TaskSupervisor:
    """Owner of RelayCore's long-lived background tasks.

    The host runs ``lifespan='off'`` and never cancels tasks a router started,
    so every background task is registered here and only :meth:`cancel_all`
    (invoked from :meth:`RelayCore.shutdown`, i.e. plugin disable/teardown)
    cancels it. Short-lived per-connection work stays in
    ``RelayCore._client_tasks`` and is cancelled by the WS drain.
    """

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    def spawn(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)
        self._tasks[name] = task
        task.add_done_callback(lambda done, task_name=name: self._finished(task_name, done))
        return task

    @staticmethod
    def _finished(name: str, task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.warning("relay background task %s failed: %s", name, error)

    def task_names(self) -> list[str]:
        return sorted(self._tasks)

    async def cancel_all(self) -> None:
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class RelayCore:
    """All mutable state for the in-process relay (the ``RelayServer`` shape,
    minus aiohttp). The HTTP handlers in ``server.py`` keep working unchanged:
    they receive this object as ``request.app['server']`` through the Starlette
    compatibility adapter in ``routes.py``."""

    def __init__(self, config: Optional[RelayConfig] = None) -> None:
        from .auth import PairingManager, RateLimiter, SessionManager
        from .channels.bridge import BridgeHandler
        from .channels.chat import ChatHandler
        from .channels.desktop import DesktopChannel
        from .channels.notifications import NotificationsChannel
        from .channels.proactive import ProactiveChannel
        from .channels.terminal import TerminalHandler
        from .channels.tui import TuiHandler
        from .media import MediaRegistry
        from .model_capabilities import ModelCapabilityResolver
        from .realtime_agent import RealtimeAgentHandler
        from .realtime_voice import RealtimeVoiceHandler
        from .voice import VoiceHandler
        from .voice_output import VoiceOutputHandler

        self.config = config if config is not None else RelayConfig.from_env()
        config = self.config
        self.start_time: float = time.monotonic()

        # Secure Link / pinned-TLS facade state — kept for handler parity only.
        # In-process there is no second listener, so no identity setup runs and
        # no candidate is ever advertised (see module docstring).
        self.secure_proxy_internal_secret = secrets.token_urlsafe(32)
        self.secure_proxy_candidate: dict[str, Any] | None = None
        self.secure_proxy_runner: Any = None
        self.secure_link_connector: Any = None
        self.secure_link_route_credentials: dict[str, dict[str, Any]] = {}
        self.secure_link_route_lock = asyncio.Lock()
        self.secure_link_broker_error: str | None = None
        broker_url = config.secure_link_broker_url
        broker_token = config.secure_link_broker_host_token
        if (broker_url or broker_token) and not config.experimental_reach_enabled:
            self.secure_link_broker_error = (
                "Hermes Reach is experimental; set "
                "RELAY_EXPERIMENTAL_REACH_ENABLED=1 to enable it explicitly"
            )
        elif broker_url or broker_token:
            if not (broker_url and broker_token):
                self.secure_link_broker_error = (
                    "broker URL and host registration token must be configured together"
                )
            elif self.secure_proxy_candidate is None:
                self.secure_link_broker_error = (
                    "local Hermes Secure Link must be available before broker reachability"
                )

        # Auth — sessions persist to ``config.session_persistence_path``
        # (``from_env`` → ``~/.hermes/hermes-relay-sessions.json``; a directly
        # constructed ``RelayConfig()`` stays in-memory, preserving test isolation).
        self.pairing = PairingManager()
        self.sessions = SessionManager(persistence_path=config.session_persistence_path)
        self.rate_limiter = RateLimiter()

        # Media registry — inbound media from tools (screenshots, etc.)
        self.media = MediaRegistry(
            max_entries=config.media_lru_cap,
            ttl_seconds=config.media_ttl_seconds,
            max_size_bytes=config.media_max_size_mb * 1024 * 1024,
            allowed_roots=config.media_allowed_roots or None,
            strict_sandbox=config.media_strict_sandbox,
        )

        # Voice handlers — TTS / STT bridge to the hermes-agent venv tools
        self.voice = VoiceHandler(config)
        self.voice_output = VoiceOutputHandler(config)
        self.realtime_voice = RealtimeVoiceHandler(config)
        self.realtime_agent = RealtimeAgentHandler(config)
        self.model_capabilities = ModelCapabilityResolver(config)

        # Channel handlers
        self.chat = ChatHandler(webapi_url=config.webapi_url)
        self.terminal = TerminalHandler(default_shell=config.terminal_shell)
        self.bridge = BridgeHandler()
        self.tui = TuiHandler()
        self.notifications = NotificationsChannel()
        self.proactive = ProactiveChannel()
        # Durable fallback for realtime voice: a background run whose result
        # never reached the phone is pushed as a proactive phone message.
        self.realtime_agent.proactive_push = self.proactive.push
        self.desktop = DesktopChannel()

        # Connected clients: connection → session token, per-connection tasks,
        # and negotiated websocket capabilities — same maps RelayServer exposed,
        # keyed by the Starlette connection adapter from routes.py.
        self._clients: dict[Any, str] = {}
        self._client_tasks: dict[Any, set[asyncio.Task[Any]]] = {}
        self._client_capabilities: dict[Any, dict[str, Any]] = {}

        self._supervisor = TaskSupervisor()
        self._started = False
        self._pairing_preset_done = False

    # ── Lifecycle ──────────────────────────────────────────────────────

    async def ensure_started(self) -> None:
        """Idempotently start the core's background loops (first request/socket).

        Runs on the event loop without awaiting before flipping the flag, so
        concurrent first callers cannot double-spawn. The CLI-era
        ``RELAY_PAIRING_CODE`` pre-registration (formerly ``main()``) happens
        here too, since in-process there is no CLI entry point.
        """
        if self._started:
            return
        self._started = True
        self._supervisor.spawn(self._profile_rescan_loop(), name="profile-rescan-loop")
        self._supervisor.spawn(self._media_cleanup_loop(), name="media-cleanup-loop")
        if not self._pairing_preset_done:
            self._pairing_preset_done = True
            preset = (os.environ.get("RELAY_PAIRING_CODE") or "").strip()
            if preset:
                if self.pairing.register_code(preset):
                    logger.info("Pre-registered pairing code from RELAY_PAIRING_CODE")
                else:
                    logger.error(
                        "Failed to pre-register RELAY_PAIRING_CODE %r — must be %d chars",
                        preset.upper(),
                        6,
                    )

    # ── Background loops (moved out of server.py: the core keeps no import
    #    of the aiohttp module this router replaces) ─────────────────────

    async def _media_cleanup_loop(self) -> None:
        """Retire expired relay-owned uploads even when no media is requested
        (formerly ``create_app``'s ``on_cleanup``-owned task)."""
        while True:
            await asyncio.sleep(_MEDIA_CLEANUP_INTERVAL_SECONDS)
            await self.media.cleanup()

    async def _profile_rescan_loop(self) -> None:
        """Rescan the profile tree every ``_PROFILE_RESCAN_INTERVAL_SECONDS``
        and broadcast ``profiles.updated`` whenever the array differs from the
        cached snapshot. Cancellation-safe: the supervisor cancels it on
        shutdown (the host cancels nothing for us)."""
        from .config import _load_profiles

        while True:
            await asyncio.sleep(_PROFILE_RESCAN_INTERVAL_SECONDS)
            try:
                fresh = _load_profiles(
                    self.config.hermes_config_path,
                    enabled=self.config.profile_discovery_enabled,
                    base_api_url=self.config.webapi_url,
                )
            except Exception:
                logger.warning(
                    "profile rescan: _load_profiles raised — skipping cycle",
                    exc_info=True,
                )
                continue
            if fresh == self.config.profiles:
                continue
            self.config.profiles = fresh
            logger.info(
                "profile rescan: reshape detected — broadcasting profiles.updated to %d client(s)",
                len(self._clients),
            )
            await self._broadcast_profiles_updated(fresh)

    async def _broadcast_profiles_updated(self, profiles: list[dict[str, Any]]) -> None:
        """Send ``pairing/profiles.updated`` to every connected client — same
        wire contract as ``server._broadcast_profiles_updated``: iterate a
        snapshot so a disconnect mid-send cannot blow up the loop."""
        blob = json.dumps(
            {
                "channel": "pairing",
                "type": "profiles.updated",
                "id": str(uuid.uuid4()),
                "payload": {"profiles": profiles},
            }
        )
        for conn in list(self._clients):
            if conn.closed:
                continue
            try:
                await conn.send_str(blob)
            except ConnectionResetError:
                continue  # disconnect cleanup removes it on the next read tick
            except Exception:  # noqa: BLE001 — one dead socket must not stop the fanout
                logger.debug("profiles.updated broadcast: send failed for one ws", exc_info=True)

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def shutdown(self) -> None:
        """Tear the core down: cancel supervisor tasks, cancel every
        per-client task, close channel handlers and client connections.

        Nothing else in the process will do this for us — the host never
        cancels router-started tasks — so the plugin-disable watcher must
        ``await get_core().shutdown()``.
        """
        await self._supervisor.cancel_all()

        client_tasks = [task for tasks in list(self._client_tasks.values()) for task in tasks]
        for task in client_tasks:
            task.cancel()
        if client_tasks:
            await asyncio.gather(*client_tasks, return_exceptions=True)
        self._client_tasks.clear()

        for closer in (
            self.chat,
            self.terminal,
            self.bridge,
            self.desktop,
            self.tui,
            self.proactive,
            self.media,
        ):
            try:
                await closer.close()
            except Exception:  # noqa: BLE001 — teardown must not abort mid-way
                logger.warning("%s close failed", type(closer).__name__, exc_info=True)

        for conn in list(self._clients):
            try:
                await conn.close(code=1001, message=b"server shutting down")
            except Exception:  # noqa: BLE001
                pass
        self._clients.clear()
        self._client_capabilities.clear()
        self._started = False
        logger.info("Relay core shut down — all connections closed")

    async def close(self) -> None:
        """``RelayServer.close()`` parity for callers that expect that name."""
        await self.shutdown()


# ── Process-global singleton ────────────────────────────────────────────


def _singleton_bucket() -> types.ModuleType:
    """The stable module the singleton lives on.

    ``_hermes_relay_plugin_pkg`` is the alias ``plugin_api.py`` synthesizes
    when the dashboard loads plugin modules standalone; it survives
    ``web_server_plugin_remount`` (the alias is looked up in ``sys.modules``
    first), which is exactly why the core is stored there rather than as a
    plain module global of a module that gets re-imported. When this package
    was imported through its real name first, we create the alias ourselves so
    every later load path shares one bucket.
    """
    pkg = sys.modules.get(_PLUGIN_PKG_ALIAS)
    if pkg is None:
        plugin_dir = Path(__file__).resolve().parent.parent
        pkg = types.ModuleType(_PLUGIN_PKG_ALIAS)
        pkg.__path__ = [str(plugin_dir)]  # type: ignore[attr-defined]
        pkg.__package__ = _PLUGIN_PKG_ALIAS
        sys.modules[_PLUGIN_PKG_ALIAS] = pkg
    return pkg


def get_core(config: Optional[RelayConfig] = None) -> RelayCore:
    """Return the process-global :class:`RelayCore`, constructing it on first
    use (no sockets, no background tasks — those start on
    :meth:`RelayCore.ensure_started`, which the router calls). A ``config``
    passed after the core exists is ignored: identity wins across remounts.
    """
    bucket = _singleton_bucket()
    core = getattr(bucket, _SINGLETON_ATTR, None)
    if core is None:
        core = RelayCore(config)
        setattr(bucket, _SINGLETON_ATTR, core)
    elif config is not None:
        logger.debug("get_core: core already exists; ignoring the passed config")
    return core


def current_core() -> RelayCore | None:
    """The singleton if one exists, else ``None`` (never constructs)."""
    return getattr(_singleton_bucket(), _SINGLETON_ATTR, None)


def reset_core_for_tests() -> None:
    """Drop the singleton (tests only; does NOT shut the old core down —
    the caller must first ``await core.shutdown()`` if it was started)."""
    setattr(_singleton_bucket(), _SINGLETON_ATTR, None)


__all__ = [
    "RelayCore",
    "TaskSupervisor",
    "get_core",
    "current_core",
    "reset_core_for_tests",
]

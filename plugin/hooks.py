"""Lifecycle hooks for the Hermes Agent Assistant plugin.

Registered via ``ctx.register_hook(...)``. Session-start takes a cheap
in-process RelayCore snapshot (the standalone ``:8767`` listener is gone) and
performs the relay's lazy init; turn-boundary hooks also persist the stable
credential-pool entry selected by the live Gateway session so Relay can
report the correct account without ever receiving its token.

In-process relay lifecycle (Option A)
-------------------------------------
There is no lifespan hook to hang this off — the host webapp runs
``lifespan='off'`` and uvicorn never cancels tasks a router started — so this
module owns both halves:

* ``ensure_relay_runtime()`` (from ``on_session_start``) schedules
  ``RelayCore.ensure_started()``: the supervisor loops and the
  ``RELAY_PAIRING_CODE`` preset the retired ``hermes relay start`` used to
  do. Idempotent, and scheduled rather than awaited.
* ``arm_relay_disable_watch()`` (from ``register_hooks``) starts the
  plugin-disable watcher that awaits ``RelayCore.shutdown()`` — the only
  thing that cancels the TaskSupervisor loops. It polls the same gate
  routes.py's per-connection drain uses, spawned through ``ctx.spawn_task``
  when the host offers it (so a plugin unload cancels it too).

IMPORTANT — runs in the gateway process
---------------------------------------
``on_session_start`` is fired *synchronously* inside the agent core
(``agent/conversation_loop.py``) on the first turn of every new session.
The host already wraps each callback in its own ``try/except``, but this
handler MUST independently stay cheap and non-throwing:

  * No blocking work, no heavy I/O, no sockets — reading the existing core
    singleton and scheduling one task; no relay imports until the relay is
    actually in use.
  * Everything wrapped in ``try/except``; any failure is swallowed and
    logged at DEBUG so it can NEVER slow down or crash a session.

The cached snapshot is intentionally lightweight: it lets other code (or a
future context contribution) know whether the relay core was up in this
process at session start. We deliberately do NOT inject context into the
turn here — keeping the hook a pure, side-effect-light observer.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


# Last relay-health snapshot taken at session start. Read-only for the rest
# of the process; updated only by the hook below. Shape:
#   {"reachable": bool, "checked_at": float, "version": str|None,
#    "clients": int|None, "sessions": int|None, "error": str|None}
_LAST_HEALTH: Optional[Dict[str, Any]] = None

# ── In-process relay lifecycle (Option A) ───────────────────────────────────
# The standalone :8767 listener is gone: RelayCore lives in THIS process, so
# starting it and tearing it down both hang off this module — the host has no
# plugin lifespan hook (its webapp runs ``lifespan='off'``) and uvicorn never
# cancels tasks a router started.

#: Plugin-disable poll cadence — the same 2 s routes.py's per-connection drain
#: watcher uses, so sockets and the core flip on one signal.
_DISABLE_POLL_SECONDS = 2.0

# The plugin ctx (captured at register, for host-supervised ``spawn_task``)
# and the two lifecycle tasks we own. Both tasks are None until first use.
_RELAY_CTX: Any = None
_RELAY_START_TASK: Optional["asyncio.Task[Any]"] = None
_RELAY_WATCH_TASK: Optional["asyncio.Task[Any]"] = None


def _existing_core() -> Any:
    """The RelayCore singleton if it exists, without importing the relay.

    Mirrors ``relay.core.current_core``'s read of the stable
    ``_hermes_relay_plugin_pkg`` bucket (attribute ``hermes_relay_core``), so
    the watcher can idle from plugin load onward without dragging server.py's
    import graph in before anything actually needs the relay.
    """
    pkg = sys.modules.get("_hermes_relay_plugin_pkg")
    if pkg is None:
        return None
    return getattr(pkg, "hermes_relay_core", None)


def _spawn_lifecycle_task(coro: Any, name: str) -> Optional["asyncio.Task[Any]"]:
    """Spawn one lifecycle coroutine.

    Prefers the host's ``ctx.spawn_task`` (supervised: a plugin unload or
    force-reload cancels it) and falls back to a plain task on the running
    loop. Returns ``None`` when no loop can take it; the coroutine is closed
    in that case so it never leaks an "unawaited coroutine" warning.
    """
    ctx = _RELAY_CTX
    if ctx is not None:
        spawn = getattr(ctx, "spawn_task", None)
        if callable(spawn):
            try:
                return spawn(coro, name=name)
            except (AttributeError, RuntimeError, TypeError):
                pass  # older host without spawn_task, or no running loop yet
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        logger.debug("no running loop; relay task %s not spawned", name)
        return None
    try:
        return loop.create_task(coro, name=name)
    except Exception:  # noqa: BLE001 — arming must never raise into a hook
        coro.close()
        logger.debug("relay task %s could not be spawned", name, exc_info=True)
        return None


async def _relay_start() -> None:
    """``RelayCore.ensure_started()``: supervisor loops + pairing-code preset."""
    try:
        from .relay.core import get_core

        await get_core().ensure_started()
    except Exception:  # noqa: BLE001 — lifecycle must never surface in a hook
        logger.warning("in-process relay core failed to start", exc_info=True)


async def _relay_disable_watch() -> None:
    """Await ``RelayCore.shutdown()`` once the plugin reports disabled.

    ``shutdown`` is what explicitly cancels the TaskSupervisor loops — uvicorn
    will not — plus per-client tasks and channel handlers. The gate is the
    same tri-state check routes.py's per-connection drain polls (never act on
    ``None``: a bare environment has no dashboard that could disable us).
    While no core exists there is nothing to tear down, so the loop idles
    without importing the relay.
    """
    while True:
        await asyncio.sleep(_DISABLE_POLL_SECONDS)
        core = _existing_core()
        if core is None:
            continue
        from .relay.routes import _dashboard_plugin_state

        if _dashboard_plugin_state() is not False:
            continue
        logger.info("Relay plugin disabled — shutting the in-process relay core down")
        try:
            await core.shutdown()
        except Exception:  # noqa: BLE001 — teardown logs and finishes regardless
            logger.warning("relay core shutdown failed", exc_info=True)
        return


def arm_relay_disable_watch() -> bool:
    """Arm the plugin-disable watcher once (idempotent, never raises)."""
    global _RELAY_WATCH_TASK
    try:
        task = _RELAY_WATCH_TASK
        if task is not None and not task.done():
            return True
        _RELAY_WATCH_TASK = _spawn_lifecycle_task(
            _relay_disable_watch(), "relay-disable-watch"
        )
        return _RELAY_WATCH_TASK is not None
    except Exception:  # noqa: BLE001 — arming must never break plugin load
        logger.debug("relay disable watcher not armed", exc_info=True)
        return False


def ensure_relay_runtime() -> None:
    """Lazy-init RelayCore and arm the disable watcher (idempotent, never raises).

    Scheduled rather than awaited: ``on_session_start`` sits on the
    conversation hot path. With no running loop here, ``routes.py``'s first
    request/socket still starts the core itself (its own ``ensure_started``);
    only the watcher waits for this call or the ctx spawn at register time.
    """
    global _RELAY_START_TASK
    try:
        task = _RELAY_START_TASK
        if task is None or task.done():
            _RELAY_START_TASK = _spawn_lifecycle_task(_relay_start(), "relay-core-start")
    except Exception:  # noqa: BLE001 — never throw out of a hook
        logger.debug("relay core start not scheduled", exc_info=True)
    arm_relay_disable_watch()


def get_last_health() -> Optional[Dict[str, Any]]:
    """Return the most recent session-start relay snapshot, if any."""
    return _LAST_HEALTH


def on_session_start(**kwargs: Any) -> None:
    """Cheap, non-throwing in-process relay snapshot at session start.

    Accepts ``**kwargs`` only — the host passes ``session_id``, ``model``,
    ``platform``, and a framework-injected ``telemetry_schema_version`` (and
    may add more later). We read none of them; ``**kwargs`` keeps this
    forward-compatible and prevents a signature mismatch from ever raising.

    Also the relay's first gateway-side use: schedules
    ``RelayCore.ensure_started()`` and arms the plugin-disable watcher (both
    idempotent, both scheduled — never awaited on this hot path).

    Returns ``None`` (no context injection) so this stays a pure observer.
    """
    global _LAST_HEALTH
    snapshot: Dict[str, Any] = {
        "reachable": False,
        "checked_at": time.time(),
        "version": None,
        "clients": None,
        "sessions": None,
        "error": None,
    }
    try:
        ensure_relay_runtime()
    except Exception as exc:  # noqa: BLE001 — belt-and-suspenders, never throw
        snapshot["error"] = str(exc)
        logger.debug("relay runtime init skipped: %s", exc)
    try:
        core = _existing_core()
        if core is None:
            # First use just scheduled the start — no core object yet (and
            # nothing has dialled a relay route either, or routes.py would
            # have constructed it there).
            snapshot["error"] = "relay core starting"
        else:
            from .relay import __version__ as relay_version

            snapshot.update(
                reachable=True,
                version=relay_version,
                clients=core.client_count,
                sessions=core.sessions.active_count(),
            )
            logger.debug(
                "hermes-relay core in-process at session start "
                "(v%s, clients=%s, sessions=%s)",
                relay_version,
                snapshot["clients"],
                snapshot["sessions"],
            )
    except Exception as exc:  # noqa: BLE001 — belt-and-suspenders, never throw
        snapshot["error"] = str(exc)
        logger.debug("on_session_start relay snapshot failed: %s", exc)

    _LAST_HEALTH = snapshot
    return None


def resolve_live_active_credential(session_id: str) -> dict[str, Any] | None:
    """Resolve a live Gateway session's active credential without exposing it."""
    session_id = str(session_id or "").strip()
    if not session_id:
        return None
    try:
        from tui_gateway import server as gateway_server

        sessions = getattr(gateway_server, "_sessions", {})

        def resolve_record():
            direct = sessions.get(session_id)
            if isinstance(direct, dict):
                return session_id, direct
            for gateway_id, candidate in sessions.items():
                if not isinstance(candidate, dict):
                    continue
                agent = candidate.get("agent")
                aliases = {
                    str(candidate.get("session_key") or ""),
                    str(getattr(agent, "session_id", "") or ""),
                }
                if session_id in aliases:
                    return str(gateway_id), candidate
            return None, None

        lock = getattr(gateway_server, "_sessions_lock", None)
        if lock is None:
            gateway_id, record = resolve_record()
        else:
            with lock:
                gateway_id, record = resolve_record()
        if not isinstance(record, dict):
            return None
        agent = record.get("agent")
        credential_id = str(getattr(agent, "_credential_pool_entry_id", "") or "").strip()
        pool = getattr(agent, "_credential_pool", None)
        provider_id = str(getattr(pool, "provider", "") or "").strip()
        if not credential_id or not provider_id:
            return None

        raw_home = record.get("profile_home")
        if raw_home:
            profile_home = Path(raw_home).expanduser().resolve()
        else:
            from hermes_constants import get_hermes_home

            profile_home = Path(get_hermes_home()).expanduser().resolve()
        aliases = {
            value
            for value in (
                session_id,
                str(gateway_id or ""),
                str(record.get("session_key") or ""),
                str(getattr(agent, "session_id", "") or ""),
            )
            if value
        }
        return {
            "profile_home": profile_home,
            "provider_id": provider_id,
            "credential_id": credential_id,
            "session_ids": aliases,
        }
    except Exception as exc:  # noqa: BLE001 -- live lookup must fail open
        logger.debug("active credential lookup skipped: %s", exc)
        return None


def capture_active_credential(**kwargs: Any) -> None:
    """Persist the current live session's stable credential id, if available."""
    try:
        resolved = resolve_live_active_credential(str(kwargs.get("session_id") or ""))
        if resolved is None:
            return None
        from .relay.active_credentials import record_active_credential_aliases

        record_active_credential_aliases(
            resolved["profile_home"],
            session_ids=resolved["session_ids"],
            provider_id=resolved["provider_id"],
            credential_id=resolved["credential_id"],
        )
    except Exception as exc:  # noqa: BLE001 -- this hook must always fail open
        logger.debug("active credential capture skipped: %s", exc)
    return None


def register_hooks(ctx) -> None:
    """Register the lifecycle hooks and arm the in-process relay watcher.

    Guarded so an older hermes-agent build without ``register_hook`` cannot
    break tool/CLI/slash registration in :func:`plugin.register`. The ctx is
    kept for ``spawn_task`` too: the plugin-disable watcher that awaits
    ``RelayCore.shutdown()`` is host-supervised through it when available
    (cancelled on plugin unload) and armed here, so a relay core started by
    any route — not only by a session — is torn down when the plugin is
    disabled.
    """
    global _RELAY_CTX
    _RELAY_CTX = ctx
    arm_relay_disable_watch()
    try:
        ctx.register_hook("on_session_start", on_session_start)
    except (AttributeError, TypeError, ValueError) as exc:
        logger.debug("register_hook unavailable; skipping on_session_start: %s", exc)
        return
    for hook_name in ("pre_llm_call", "post_llm_call"):
        try:
            ctx.register_hook(hook_name, capture_active_credential)
        except (AttributeError, TypeError, ValueError) as exc:
            logger.debug("register_hook unavailable; skipping %s: %s", hook_name, exc)

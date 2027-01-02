"""In-session ``/relay`` slash command for the Hermes Agent Assistant plugin.

Registered via ``ctx.register_command("relay", handler)`` so it is usable
mid-conversation from any platform (CLI, Telegram, Discord, TUI, …). The
host calls the handler with a single ``raw_args: str`` and expects a
``str | None`` reply suitable for a chat message.

Subcommands (parsed out of ``raw_args`` by :func:`relay_slash_handler`):

    /relay status       Relay reachability + connected-phone summary
    /relay devices      Paired-device list (loopback ``GET /sessions``)
    /relay revoke ID    Revoke a paired device by token prefix
    /relay pair         Mint a fresh 6-char pairing code on the running relay
    /relay help         This help text

All of the real work is delegated to the existing relay logic
(:mod:`plugin.status`, :mod:`plugin.pair`, and the relay's loopback HTTP
surface) so this module stays a thin chat-facing veneer. Option A: when the
relay core is live in THIS process (the webapp/gateway host serves it
in-process), ``pair`` / ``status`` / ``devices`` / ``revoke`` talk to
:class:`RelayCore` directly — no HTTP hop; the loopback HTTP paths remain as
the out-of-process fallback (now against the webapp's plugin prefix — the
standalone ``:8767`` listener is retired). Every handler is fully
``try/except``-guarded: a failure returns a friendly one-line message,
never an exception into the host dispatch loop.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

logger = logging.getLogger(__name__)


# ── Shared helpers ────────────────────────────────────────────────────────────


def _relay_port() -> int:
    """Resolve the legacy loopback relay port (``$RELAY_PORT`` or 8767).

    Legacy/out-of-process fallback only (``fetch_status`` still takes a
    port) — the Option A primary lane is the in-process core
    (:func:`_relay_core`), which needs no port at all. New HTTP fallbacks
    and all user-facing messages target :func:`_relay_ingress_base`.
    """
    raw = (os.environ.get("RELAY_PORT") or "").strip()
    if raw:
        try:
            return int(raw)
        except ValueError:
            logger.debug("Ignoring invalid RELAY_PORT=%r; using 8767", raw)
    return 8767


def _relay_ingress_base() -> str:
    """Loopback base of the mounted relay router (Option A).

    The standalone ``:8767`` listener is retired: fallback HTTP calls and
    chat messages point at the webapp host's plugin ingress instead
    (``HERMES_RELAY_PLUGIN_BASE`` / dashboard-URL aware via plugin.pair).
    """
    from .pair import RELAY_PLUGIN_PREFIX, _relay_plugin_http_base

    return f"{_relay_plugin_http_base()}{RELAY_PLUGIN_PREFIX}"


def _ingress_request(url: str, method: str) -> urllib.request.Request:
    """Ingress request carrying the dashboard session token when provisioned."""
    from .pair import _session_token_headers

    return urllib.request.Request(
        url, method=method, headers=_session_token_headers()
    )


def _relay_core() -> Any:
    """The in-process relay core (Option A), or ``None`` outside the
    webapp/gateway process (callers then use their loopback HTTP fallback)."""
    try:
        from .relay.core import current_core

        return current_core()
    except Exception:  # noqa: BLE001 - bare/standalone environment
        return None


def _session_entry(session: Any) -> dict:
    """One paired device for the ``/relay devices`` renderer — the fields of
    the relay's ``GET /sessions`` shape that this command displays."""
    return {
        "token_prefix": str(getattr(session, "token", ""))[:8],
        "device_name": getattr(session, "device_name", None),
        "client_surface": getattr(session, "client_surface", None),
        "last_seen": getattr(session, "last_seen", None),
    }


def _fmt_age(seconds: Optional[float]) -> str:
    """Render a seconds-ago value as a compact human string."""
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return "?"
    s = int(seconds)
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


# ── /relay status ─────────────────────────────────────────────────────────────


def _render_status(data: dict, port: Optional[int]) -> str:
    """Render one ``/bridge/status`` payload for chat (shared by both lanes)."""
    if not data.get("phone_connected"):
        reason = data.get("error") or "no phone connected"
        where = f" on :{port}" if port is not None else ""
        return f"Relay is up{where}, but no phone is connected ({reason})."

    # Connected — surface the device line + a couple of quick facts.
    parts = ["Relay up — phone connected."]
    device = data.get("device")
    if not isinstance(device, dict):
        device = {}
    name = device.get("name")
    battery = device.get("battery_percent")
    last_seen = data.get("last_seen_seconds_ago")
    if name:
        parts.append(f"Device: {name}.")
    if isinstance(battery, (int, float)):
        parts.append(f"Battery: {int(battery)}%.")
    if isinstance(last_seen, (int, float)):
        parts.append(f"Last seen {_fmt_age(last_seen)}.")
    return " ".join(parts)


def _cmd_status() -> str:
    """Concise relay-reachability + phone-connection summary for chat.

    Primary lane: the in-process relay core (Option A). Fallback: the
    canonical read-only fetcher from the status CLI, so the chat reply and
    `hermes-status` agree on parsing/exit semantics when this process does
    not host the relay.
    """
    core = _relay_core()
    if core is not None:
        try:
            data = core.bridge.status_payload(None)
        except Exception as exc:
            if getattr(exc, "status_code", None) == 503:
                return _render_status(
                    {"phone_connected": False, "error": "no phone connected"}, None
                )
            return _render_status(
                {"phone_connected": False, "error": str(exc)}, None
            )
        return _render_status(dict(data), None)

    from .status import (
        EXIT_NO_PHONE,
        EXIT_OK,
        EXIT_RELAY_UNREACHABLE,
        fetch_status,
    )

    port = _relay_port()
    code, data, err = fetch_status(port, timeout_s=2.0)

    if code == EXIT_RELAY_UNREACHABLE:
        return (
            f"Relay unreachable ({err or 'not running'}). The relay is "
            "in-process, served by the webapp — start it with "
            "`hermes dashboard`."
        )

    data = data or {}
    if code in (EXIT_OK, EXIT_NO_PHONE):
        return _render_status(data, port)
    reason = data.get("error") or err or "no phone connected"
    return _render_status({"phone_connected": False, "error": reason}, port)


# ── /relay devices ────────────────────────────────────────────────────────────


def _cmd_devices() -> str:
    """List paired devices.

    Primary lane: the in-process relay session store (Option A). Fallback:
    the relay's loopback ``GET /sessions``. The response only ever carries
    token *prefixes*, never full tokens.
    """
    core = _relay_core()
    if core is not None:
        try:
            sessions: list = sorted(
                (_session_entry(s) for s in core.sessions.list_sessions()),
                key=lambda entry: entry.get("last_seen") or 0.0,
                reverse=True,
            )
        except Exception as exc:  # noqa: BLE001
            return f"Could not list devices — relay session store unavailable ({exc})."
    else:
        url = f"{_relay_ingress_base()}/sessions"
        req = _ingress_request(url, "GET")
        try:
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
            return (
                f"Could not list devices — relay unreachable at {url} "
                f"({exc})."
            )
        sessions = payload.get("sessions") if isinstance(payload, dict) else None
        if not isinstance(sessions, list):
            sessions = []

    if not sessions:
        return "No paired devices. Run `/relay pair` to mint a pairing code."

    lines = [f"Paired devices ({len(sessions)}):"]
    for s in sessions:
        if not isinstance(s, dict):
            continue
        name = s.get("device_name") or "unknown device"
        prefix = s.get("token_prefix") or "????????"
        surface = s.get("client_surface") or ""
        last = _fmt_age(_seconds_since(s.get("last_seen")))
        suffix = f" [{surface}]" if surface else ""
        lines.append(f"  • {name}{suffix} — {prefix}… (seen {last})")
    return "\n".join(lines)


def _cmd_revoke(token_prefix: str) -> str:
    """Revoke one paired device.

    Primary lane: the in-process relay session store (Option A). Fallback:
    the relay's loopback operator path.
    """
    prefix = token_prefix.strip()
    if len(prefix) < 4:
        return "Usage: `/relay revoke <token-prefix>` (at least 4 characters)."

    core = _relay_core()
    if core is not None:
        try:
            matches = core.sessions.find_by_prefix(prefix)
        except Exception as exc:  # noqa: BLE001
            return f"Could not revoke `{prefix}` — session store unavailable ({exc})."
        if len(matches) == 0:
            return f"No paired device matches `{prefix}`. Run `/relay devices` to refresh."
        if len(matches) > 1:
            return f"More than one device matches `{prefix}`. Use a longer token prefix."
        try:
            confirmed = bool(core.sessions.revoke_session(matches[0].token))
        except Exception as exc:  # noqa: BLE001
            return f"Could not revoke `{prefix}` — {exc}"
        if confirmed:
            return f"Revoked paired device `{prefix}`."
        return f"Relay did not confirm revocation for `{prefix}`."

    port = _relay_port()
    encoded_prefix = urllib.parse.quote(prefix, safe="")
    url = f"{_relay_ingress_base()}/sessions/{encoded_prefix}"
    req = _ingress_request(url, "DELETE")
    try:
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return f"No paired device matches `{prefix}`. Run `/relay devices` to refresh."
        if exc.code == 409:
            return f"More than one device matches `{prefix}`. Use a longer token prefix."
        return f"Could not revoke `{prefix}` — relay returned HTTP {exc.code}."
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return (
            f"Could not revoke `{prefix}` — relay unreachable at "
            f"{url} ({exc})."
        )

    if isinstance(payload, dict) and payload.get("ok") is True:
        return f"Revoked paired device `{prefix}`."
    return f"Relay did not confirm revocation for `{prefix}`."


def _seconds_since(epoch_ts: Any) -> Optional[float]:
    """Convert an absolute epoch ``last_seen`` to seconds-ago (best effort)."""
    if not isinstance(epoch_ts, (int, float)):
        return None
    import time

    delta = time.time() - float(epoch_ts)
    return delta if delta >= 0 else 0.0


# ── /relay pair ───────────────────────────────────────────────────────────────


def _cmd_pair() -> str:
    """Mint a fresh pairing code.

    Primary lane: the in-process relay pairing manager (Option A — this
    process hosts the relay, so registration is a direct call). Fallback:
    the same path as ``hermes pair --register-code`` — generate a 6-char code
    locally, then pre-register it with the relay via the loopback-only
    ``POST /pairing/register`` endpoint. The phone claims the code to
    complete pairing.
    """
    from .pair import _generate_relay_code, register_relay_code, render_host_connection_routes

    code = _generate_relay_code()
    core = _relay_core()
    if core is not None:
        try:
            ok = bool(core.pairing.register_code(code))
        except Exception:  # noqa: BLE001
            logger.debug("in-process pairing registration failed", exc_info=True)
            ok = False
    else:
        ok = register_relay_code(_relay_port(), code, timeout_s=2.0)
    if not ok:
        detail = (
            ""
            if core is not None
            else f" (pairing ingress unreachable at {_relay_ingress_base()}/health)"
        )
        return (
            f"Could not mint a pairing code — pairing registration failed{detail}. "
            "Is the Hermes webapp running on this host?"
        )
    try:
        routes = render_host_connection_routes()
    except (OSError, ValueError):
        routes = "Could not read connection addresses. Run `hermes pair` on the host."
    return (
        f"Pairing code: {code}\n"
        f"{routes}\n"
        "Enter it in the Hermes Agent Assistant app (Pair → enter code) within the "
        "pairing window. For a scannable QR, run `hermes pair` in a terminal "
        "on the relay host."
    )


# ── Help + dispatch ───────────────────────────────────────────────────────────

_HELP = (
    "/relay — Hermes Agent Assistant control\n"
    "  status   Relay reachability + connected-phone summary\n"
    "  devices  List paired devices\n"
    "  revoke   Revoke a device by token prefix\n"
    "  pair     Mint a fresh 6-char pairing code\n"
    "  help     Show this help"
)


def relay_slash_handler(raw_args: str) -> str:
    """Dispatch ``/relay <subcommand>`` to the matching handler.

    Signature matches the upstream ``register_command`` contract:
    ``fn(raw_args: str) -> str | None``. Always returns a string; never
    raises — each subcommand is independently guarded so a transient relay
    failure becomes a friendly chat reply instead of a host-loop exception.
    """
    argv = (raw_args or "").strip().split()
    sub = argv[0].lower() if argv else "status"

    try:
        if sub in ("help", "-h", "--help", "?"):
            return _HELP
        if sub == "status":
            return _cmd_status()
        if sub == "devices":
            return _cmd_devices()
        if sub == "revoke":
            return _cmd_revoke(argv[1] if len(argv) > 1 else "")
        if sub == "pair":
            return _cmd_pair()
        return f"Unknown subcommand '{sub}'.\n\n{_HELP}"
    except Exception as exc:  # noqa: BLE001 — never throw into host dispatch
        logger.warning("/relay %s failed: %s", sub, exc, exc_info=True)
        return f"`/relay {sub}` failed: {exc}"


def register_slash_commands(ctx) -> None:
    """Register the ``/relay`` slash command with the plugin host.

    Guarded so older hermes-agent builds without ``register_command`` (or a
    transient registration failure) cannot break tool/CLI registration in
    :func:`plugin.register`.
    """
    try:
        ctx.register_command(
            "relay",
            handler=relay_slash_handler,
            description="Hermes Agent Assistant status, paired devices, and pairing.",
            args_hint="status|devices|pair",
        )
    except (AttributeError, TypeError) as exc:
        # Older hermes-agent without register_command, or a signature
        # mismatch — degrade silently; the `hermes relay` CLI still works.
        logger.debug("register_command unavailable; skipping /relay: %s", exc)

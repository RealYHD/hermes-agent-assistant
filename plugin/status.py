"""Hermes Agent Assistant phone status CLI — pretty-prints ``GET /bridge/status``.

The symmetric counterpart to ``plugin.pair``: that tool writes phone
configuration, this tool reads phone state. Under Option A the standalone
``:8767`` listener is gone — the relay router is mounted inside the
webapp/gateway host, and this tool reads ``/bridge/status`` from that
surviving surface:

  * in-process, when the calling process already owns the RelayCore
    (the ``/relay status`` slash inside the gateway), or
  * over the loopback dashboard plugin ingress
    (``http://127.0.0.1:<webapp>/api/plugins/hermes-relay/bridge/status``,
    authenticated with ``X-Hermes-Session-Token``) from the separate
    ``hermes-status`` process.

The ingress address comes from ``HERMES_RELAY_PLUGIN_BASE`` /
``HERMES_DASHBOARD_URL``, defaulting to ``http://127.0.0.1:9119``.

Exit codes:
  * ``0`` — relay reachable, phone connected.
  * ``1`` — relay surface unreachable (webapp not running, wrong ingress,
    loopback blocked, unauthorized).
  * ``2`` — relay reachable but no phone has ever connected (the 503 case).

Usage::

    python -m plugin.status             # pretty ANSI output
    python -m plugin.status --json      # raw JSON pass-through
    hermes-status                       # shell shim (installs to ~/.local/bin)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Optional


# ── Exit codes ──────────────────────────────────────────────────────────────

EXIT_OK = 0
EXIT_RELAY_UNREACHABLE = 1
EXIT_NO_PHONE = 2


# ── Low-level fetch ─────────────────────────────────────────────────────────


def _fetch_status_in_process(
    core,
) -> tuple[int, Optional[dict], Optional[str]]:
    """Answer from the resident RelayCore — same contract as the HTTP path.

    Used when the caller lives inside the gateway (the ``/relay status``
    slash): no socket, no session token, no self-HTTP hop back into the
    event loop we're running on. Mirrors ``handle_bridge_status``'s
    mapping: a 503-class BridgeError becomes the phone-disconnected
    envelope, anything else is unreachable.
    """
    try:
        data = core.bridge.status_payload(None)
    except Exception as exc:
        if getattr(exc, "status_code", None) == 503:
            envelope: dict = {
                "phone_connected": False,
                "last_seen_seconds_ago": None,
                "error": "no phone connected",
            }
            return EXIT_NO_PHONE, envelope, "no phone connected"
        return (
            EXIT_RELAY_UNREACHABLE,
            None,
            f"relay status failed: {type(exc).__name__}: {exc}",
        )
    if not isinstance(data, dict):
        return (
            EXIT_RELAY_UNREACHABLE,
            None,
            "relay returned non-object status payload",
        )
    return EXIT_OK, data, None


def fetch_status(port: int, timeout_s: float = 5.0) -> tuple[int, Optional[dict], Optional[str]]:
    """Fetch ``/bridge/status`` from the relay's surviving Option A surface.

    In-process first: when this process owns the RelayCore the bridge state
    is read directly (see ``_fetch_status_in_process``). Otherwise the
    request goes to the loopback dashboard plugin ingress
    (``GET /api/plugins/hermes-relay/bridge/status``) with
    ``X-Hermes-Session-Token`` — the standalone ``:8767`` listener no longer
    exists.

    ``port`` is the legacy direct-relay port: accepted for call-site
    compatibility and ignored (configure the ingress via
    ``HERMES_RELAY_PLUGIN_BASE`` / ``HERMES_DASHBOARD_URL``).

    Returns a ``(exit_code, data, error_message)`` triple:

    * ``(EXIT_OK, data, None)``               — connected, normal success.
    * ``(EXIT_NO_PHONE, data, error)``        — relay alive, returned 503,
      body carries the phone-disconnected envelope.
    * ``(EXIT_RELAY_UNREACHABLE, None, msg)`` — relay surface can't be
      reached at all.
    """
    from .pair import (
        RELAY_PLUGIN_PREFIX,
        _relay_plugin_http_base,
        _session_token_headers,
        _current_relay_core,
    )

    core = _current_relay_core()
    if core is not None:
        return _fetch_status_in_process(core)

    url = f"{_relay_plugin_http_base()}{RELAY_PLUGIN_PREFIX}/bridge/status"
    req = urllib.request.Request(url, headers=_session_token_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 503:
            try:
                body = exc.read().decode("utf-8")
                data = json.loads(body) if body else {}
            except (OSError, ValueError, json.JSONDecodeError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            data.setdefault("phone_connected", False)
            msg = data.get("error") or "no phone connected"
            return EXIT_NO_PHONE, data, str(msg)
        return (
            EXIT_RELAY_UNREACHABLE,
            None,
            f"relay HTTP {exc.code}: {exc.reason}",
        )
    except (urllib.error.URLError, OSError) as exc:
        return EXIT_RELAY_UNREACHABLE, None, f"relay unreachable: {exc}"

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return (
            EXIT_RELAY_UNREACHABLE,
            None,
            f"relay returned non-JSON body: {exc}",
        )
    if not isinstance(data, dict):
        return (
            EXIT_RELAY_UNREACHABLE,
            None,
            "relay returned non-object JSON",
        )
    return EXIT_OK, data, None


# ── Rendering ───────────────────────────────────────────────────────────────


class _Palette:
    """ANSI color codes. All fields are empty strings when disabled."""

    def __init__(self, enabled: bool) -> None:
        if enabled:
            self.reset = "\033[0m"
            self.bold = "\033[1m"
            self.dim = "\033[2m"
            self.green = "\033[32m"
            self.red = "\033[31m"
            self.yellow = "\033[33m"
            self.cyan = "\033[36m"
        else:
            self.reset = self.bold = self.dim = ""
            self.green = self.red = self.yellow = self.cyan = ""

    def ok(self, s: str) -> str:
        return f"{self.green}{s}{self.reset}"

    def bad(self, s: str) -> str:
        return f"{self.red}{s}{self.reset}"

    def warn(self, s: str) -> str:
        return f"{self.yellow}{s}{self.reset}"

    def label(self, s: str) -> str:
        return f"{self.bold}{s}{self.reset}"


def _yn(value: object, palette: _Palette) -> str:
    """Render a boolean as a colored yes/no."""
    if value is True:
        return palette.ok("yes")
    if value is False:
        return palette.bad("no")
    return palette.warn("unknown")


def _granted(value: object, palette: _Palette) -> str:
    if value is True:
        return palette.ok("granted")
    if value is False:
        return palette.bad("not granted")
    return palette.warn("unknown")


def _enabled(value: object, palette: _Palette) -> str:
    if value is True:
        return palette.ok("enabled")
    if value is False:
        return palette.bad("disabled")
    return palette.warn("unknown")


def _on_off(value: object, palette: _Palette) -> str:
    if value is True:
        return palette.ok("on")
    if value is False:
        return palette.dim + "off" + palette.reset
    return palette.warn("unknown")


def render_status_block(data: dict, palette: _Palette) -> str:
    """Render the full /bridge/status envelope as a pretty text block."""
    lines: list[str] = []
    lines.append("")
    lines.append("  " + palette.label("Hermes Agent Assistant phone status"))
    lines.append("  " + "─" * 25)
    lines.append("")

    connected = data.get("phone_connected")
    last_seen = data.get("last_seen_seconds_ago")
    if connected is True:
        if isinstance(last_seen, (int, float)):
            lines.append(
                f"  Connected:  {_yn(True, palette)} (last seen {int(last_seen)}s ago)"
            )
        else:
            lines.append(f"  Connected:  {_yn(True, palette)}")
    elif connected is False:
        err = data.get("error") or "no phone connected"
        lines.append(f"  Connected:  {_yn(False, palette)} ({err})")
        lines.append("")
        return "\n".join(lines)
    else:
        lines.append(f"  Connected:  {_yn(None, palette)}")

    # Device
    device = data.get("device") or {}
    if isinstance(device, dict) and device:
        lines.append("")
        lines.append("  " + palette.label("Device"))
        name = device.get("name")
        battery = device.get("battery_percent")
        screen_on = device.get("screen_on")
        current_app = device.get("current_app")
        if name:
            lines.append(f"    Name:     {name}")
        if battery is not None:
            lines.append(f"    Battery:  {battery}%")
        lines.append(f"    Screen:   {_on_off(screen_on, palette)}")
        if current_app:
            lines.append(f"    App:      {current_app}")

    # Bridge permissions
    bridge = data.get("bridge") or {}
    if isinstance(bridge, dict) and bridge:
        lines.append("")
        lines.append("  " + palette.label("Bridge"))
        device_control = bridge.get("device_control_supported")
        if device_control is False:
            lines.append(
                "    Device control:   "
                + palette.dim
                + "unavailable (Google Play Bridge Core)"
                + palette.reset
            )
        else:
            if device_control is True:
                lines.append(
                    f"    Device control:   {_enabled(True, palette)}"
                )
            lines.append(
                f"    Master:           {_enabled(bridge.get('master_enabled'), palette)}"
            )
            lines.append(
                f"    Accessibility:    {_granted(bridge.get('accessibility_granted'), palette)}"
            )
            lines.append(
                f"    Screen capture:   {_granted(bridge.get('screen_capture_granted'), palette)}"
            )
            lines.append(
                f"    Overlay:          {_granted(bridge.get('overlay_granted'), palette)}"
            )
        lines.append(
            f"    Notifications:    {_granted(bridge.get('notification_listener_granted'), palette)}"
        )

    capabilities = data.get("capabilities") or {}
    if isinstance(capabilities, dict) and capabilities:
        permanent = capabilities.get("permanent") or []
        timed = capabilities.get("timed") or {}
        unlimited = capabilities.get("unlimited") or []
        lines.append("")
        lines.append("  " + palette.label("Capability grants"))
        lines.append(
            "    Always:  "
            + (", ".join(str(item) for item in permanent) if permanent else "none")
        )
        lines.append(
            "    Timed:   "
            + (", ".join(sorted(str(item) for item in timed)) if isinstance(timed, dict) and timed else "none")
        )
        lines.append(
            "    Until off: "
            + (", ".join(str(item) for item in unlimited) if unlimited else "none")
        )

    # Safety
    safety = data.get("safety") or {}
    if isinstance(safety, dict) and safety:
        lines.append("")
        lines.append("  " + palette.label("Safety"))
        blk = safety.get("blocklist_count")
        verbs = safety.get("destructive_verbs_count")
        auto = safety.get("auto_disable_minutes")
        at_ms = safety.get("auto_disable_at_ms")
        if blk is not None:
            lines.append(f"    Blocklist:        {blk} packages")
        if verbs is not None:
            lines.append(f"    Destructive verbs: {verbs}")
        if auto is not None:
            if at_ms:
                lines.append(
                    f"    Timed screen:     {auto} min idle (armed)"
                )
            else:
                lines.append(f"    Timed screen:     {auto} min idle")

    lines.append("")
    return "\n".join(lines)


# ── CLI entry point ─────────────────────────────────────────────────────────


def status_command(args: argparse.Namespace) -> int:
    """Core CLI handler. Returns the process exit code."""
    port = int(args.port) if args.port else int(os.getenv("RELAY_PORT", "8767"))
    code, data, err = fetch_status(port)

    if args.json:
        # Raw JSON pass-through, scripting-friendly. When the relay
        # isn't reachable we still emit a stable envelope so callers
        # can jq over it.
        if code == EXIT_OK and data is not None:
            sys.stdout.write(json.dumps(data, separators=(",", ":")) + "\n")
        elif code == EXIT_NO_PHONE and data is not None:
            sys.stdout.write(json.dumps(data, separators=(",", ":")) + "\n")
        else:
            sys.stdout.write(
                json.dumps(
                    {
                        "phone_connected": False,
                        "error": err or "relay unreachable",
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )
        return code

    palette = _Palette(sys.stdout.isatty())

    if code == EXIT_RELAY_UNREACHABLE:
        from .pair import RELAY_PLUGIN_PREFIX, _relay_plugin_http_base

        ingress = f"{_relay_plugin_http_base()}{RELAY_PLUGIN_PREFIX}"
        msg = err or "relay unreachable"
        sys.stderr.write(
            f"\n  {palette.bad('[error]')} Cannot reach hermes-relay at "
            f"{ingress}\n"
        )
        sys.stderr.write(f"  {palette.dim}{msg}{palette.reset}\n")
        sys.stderr.write(
            f"  {palette.dim}The relay is in-process, served by the webapp — "
            f"is `hermes dashboard` running,\n"
            f"  and is HERMES_DASHBOARD_SESSION_TOKEN exported for "
            f"host-side probes?{palette.reset}\n\n"
        )
        return code

    if data is None:
        # Shouldn't happen — fetch_status always returns data for
        # non-unreachable codes — but be defensive.
        sys.stderr.write(
            f"\n  {palette.bad('[error]')} Relay returned no data\n\n"
        )
        return EXIT_RELAY_UNREACHABLE

    sys.stdout.write(render_status_block(data, palette))
    return code


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hermes-status",
        description=(
            "Print the current state of the paired Hermes Agent Assistant Android "
            "phone — connection, device info, bridge permissions, safety "
            "rails. Reads /bridge/status from the in-process relay surface "
            "(resident core, or the loopback dashboard plugin ingress)."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit raw JSON instead of the pretty text block",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=(
            "Legacy direct-relay port — ignored (the standalone listener is "
            "retired); configure the ingress via HERMES_RELAY_PLUGIN_BASE / "
            "HERMES_DASHBOARD_URL"
        ),
    )
    args = parser.parse_args(argv)
    return status_command(args)


if __name__ == "__main__":
    sys.exit(main())

"""In-process client helpers for relay media (tools, pair.py, etc).

Option A: the relay runs IN-PROCESS under the webapp host, so both public
helpers here call the live :class:`~plugin.relay.core.RelayCore` directly —
on the relay's own event loop, thread-safely, from wherever the tool runs.
A loopback HTTP fallback (the webapp's plugin prefix — the standalone
``:8767`` listener is retired) covers callers with no core in their process
and keeps the old explicit-``port`` override working.

The public surface today is :func:`register_media`, used by the Android
screenshot tool to convert a temp-file path into an opaque token that the
phone can later fetch via a bearer-auth'd relay route, and
:func:`mark_media_sensitive`, which flips an existing token's sensitivity
bit without copying its bytes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import urllib.error
import urllib.request
from typing import Any, Callable

logger = logging.getLogger("hermes_relay.client")

#: Legacy explicit-port root (an operator-supplied ``port=`` / ``RELAY_PORT``
#: names the old listener root verbatim).
_DEFAULT_PORT = 8767
#: Loopback mount of the in-process relay router (``routes.py`` under the
#: webapp host's plugin prefix).
RELAY_PLUGIN_PREFIX = "/api/plugins/hermes-relay"
#: Default webapp port the relay router is mounted on.
DEFAULT_WEBAPP_PORT = 9119


def default_relay_base(port: int | None = None) -> str:
    """Loopback base URL for relay HTTP routes.

    ``port=None`` (the Option A default) → the webapp host's plugin prefix;
    an explicit port → ``http://127.0.0.1:{port}`` root (legacy override).
    """
    if port is not None:
        return f"http://127.0.0.1:{port}"
    return f"http://127.0.0.1:{DEFAULT_WEBAPP_PORT}{RELAY_PLUGIN_PREFIX}"


def _env_port() -> int | None:
    """An operator's ``RELAY_PORT`` override, else ``None`` (webapp default)."""
    raw = os.environ.get("RELAY_PORT")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        logger.warning("Invalid RELAY_PORT=%r — using webapp default", raw)
        return None


# ── In-process core access ───────────────────────────────────────────────────


def _relay_core() -> Any:
    try:
        from .core import current_core

        return current_core()
    except Exception:  # noqa: BLE001 — bare tool environment: no core here
        return None


def _relay_loop(core: Any) -> asyncio.AbstractEventLoop | None:
    """The webapp loop the relay's connections live on.

    Discovered from a live connection (``_RelayConnection._loop``): the media
    registry's locks and the proactive channel must be touched on THAT loop.
    No connection → no discoverable loop → callers use the HTTP fallback
    (served by the same webapp process).
    """
    for conn in list(getattr(core, "_clients", None) or {}):
        loop = getattr(conn, "_loop", None)
        if loop is not None and not loop.is_closed():
            return loop
    return None


def _call_core(
    coro_factory: Callable[[Any], Any],
    timeout: float,
) -> tuple[bool, Any]:
    """Run ``coro_factory(core)`` on the relay's own loop, thread-safely.

    Returns ``(handled, value)``: ``handled=False`` means the in-process lane
    is unavailable (no core, no discoverable loop, or the caller already runs
    on that loop) → the caller falls back to HTTP. ``handled=True`` with a
    ``value`` of ``None`` is an authoritative rejection from the core itself.
    """
    core = _relay_core()
    if core is None:
        return False, None
    loop = _relay_loop(core)
    if loop is None:
        return False, None
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        # Called from the relay loop itself: never block it — HTTP fallback.
        return False, None
    coro = None
    try:
        coro = coro_factory(core)
        future = asyncio.run_coroutine_threadsafe(coro, loop)
    except Exception as exc:  # noqa: BLE001 — loop closed mid-flight, etc.
        logger.debug("could not submit in-process relay call: %s", exc)
        if coro is not None:
            try:
                coro.close()
            except Exception:  # noqa: BLE001
                pass
        return False, None
    try:
        return True, future.result(timeout)
    except TimeoutError:
        logger.warning("in-process relay call timed out after %.1fs", timeout)
        return False, None
    except Exception as exc:  # noqa: BLE001 — the coroutine itself refused
        logger.debug("in-process relay call failed: %s", exc, exc_info=True)
        return True, None


# ── Loopback HTTP fallback ───────────────────────────────────────────────────


def _post_json(url: str, payload: dict, timeout: float) -> dict | None:
    """POST ``payload`` as JSON to *url*.

    Returns the parsed JSON body on HTTP 200, otherwise ``None`` (after
    logging a warning). Never raises — all network errors collapse to a
    silent ``None`` so callers can fall through to a fallback path.
    """
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                logger.warning("POST %s returned HTTP %d", url, resp.status)
                return None
            raw = resp.read().decode("utf-8")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("Relay POST returned non-JSON body")
                return None
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
        logger.warning("POST %s failed: %s", url, exc)
        return None


def _post_loopback(
    host: str,
    port: int,
    path: str,
    payload: dict,
    timeout: float,
) -> dict | None:
    """Legacy-shaped wrapper: POST to ``http://host:port{path}`` on loopback."""
    return _post_json(f"http://{host}:{port}{path}", payload, timeout)


def register_media(
    path: str,
    content_type: str,
    file_name: str | None = None,
    host: str = "127.0.0.1",
    port: int | None = None,
    timeout: float = 5.0,
    sensitive: bool = False,
    owned_file: bool = False,
) -> str | None:
    """Register ``path`` with the relay and return an opaque token.

    Primary lane: the in-process :class:`RelayCore` (Option A) — no HTTP hop.
    Fallback: loopback HTTP against the webapp's plugin prefix (or an explicit
    legacy ``port`` root when given).

    ``sensitive`` is a model-emitted hint forwarded verbatim so the relay can
    re-emit it as the ``X-Media-Sensitive`` header — no classification happens
    here. Returns ``None`` on any failure (core unavailable + relay unreachable,
    HTTP error, validation rejected). Callers should treat ``None`` as "media
    registration unavailable, fall back to bare path form".
    """
    handled, entry = _call_core(
        lambda core: core.media.register(
            path,
            content_type,
            file_name,
            sensitive=bool(sensitive),
            owned_file=bool(owned_file),
        ),
        timeout,
    )
    if handled:
        token = getattr(entry, "token", None)
        if not isinstance(token, str) or not token:
            logger.warning("Relay rejected media registration")
            return None
        return token

    payload = {
        "path": path,
        "content_type": content_type,
        "file_name": file_name,
        "sensitive": bool(sensitive),
        "owned_file": bool(owned_file),
    }
    base = default_relay_base(port if port is not None else _env_port())
    data = _post_json(f"{base}/media/register", payload, timeout)
    if data is None:
        return None

    if not data.get("ok"):
        logger.warning("Relay rejected media registration")
        return None

    token = data.get("token")
    if not token or not isinstance(token, str):
        logger.warning("Relay returned no token in /media/register response")
        return None

    return token


def mark_media_sensitive(token: str, port: int | None = None) -> bool:
    """Mark an existing relay token private without copying its image bytes.

    In-process first (the core's media registry on its own loop), loopback
    HTTP fallback against the webapp prefix / explicit legacy port root.
    """
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", token):
        return False

    handled, marked = _call_core(
        lambda core: core.media.mark_sensitive(token),
        5.0,
    )
    if handled:
        return bool(marked)

    base = default_relay_base(port if port is not None else _env_port())
    request = urllib.request.Request(
        f"{base}/media/{token}/sensitive",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5.0) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False

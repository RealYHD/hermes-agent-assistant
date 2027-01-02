"""``device.*`` pinned server→client requests for the relay transport.

Mirrors ``tui_gateway/server_requests.py`` for the relay wire: one registry,
one ``_lock``, requests written ONLY to the declaring connection — the frame
goes to that socket, only its response settles it, and no other socket's answer
is accepted. Unlike the gateway side there is no replay ever: a ``device.*``
request is never returned in a resume snapshot (its ``device.exec`` params can
carry file content), so a reconnect re-asks instead of replaying.

Wire shapes (relay envelopes, ``channel: "device"``)::

    → {"channel": "device", "type": "device.request",  "id": <rid>,
       "payload": {"id": <rid>, "method": "device.authorize"|"device.exec"|
                   "device.release", "params": {..., "session_id": <sid>}}}
    ← {"channel": "device", "type": "device.response", "id": <rid>,
       "payload": {"id"?, "result": {...}} | {"error": {"code"?, "message"?}}}
    → {"channel": "device", "type": "device.cancel",   "id": <rid>,
       "payload": {"id": <rid>, "method": <method>, "reason": <why>}}

Ids are ``drq-<12 hex>``: a distinctive prefix plus randomness, so they never
collide with envelope ids minted by either side (envelope correlation and
device correlation stay separate namespaces). A timeout, a disconnect, or an
interrupted wait emits ONE ``device.cancel`` for that request — never two —
and a response for an id that is no longer open is dropped (the wait already
returned). Frame writes are marshalled onto the connection's event loop
(:meth:`post_frame` on the connection adapter): callers run on tool/gateway
worker threads, never on the loop itself.

Blocking semantics match the native sidecar ``send``: this call blocks the
calling (worker) thread until the response, the timeout, a cancel, or a write
failure; passing ``timeout`` is seconds, ``None`` waits indefinitely. Do not
call it from the event loop thread.
"""

from __future__ import annotations

import functools
import json
import logging
import threading
import time
import uuid
from typing import Any, Callable, Optional

logger = logging.getLogger("hermes_relay.device_channel")

#: The methods this registry serves (anything else is a programming error).
DEVICE_METHODS = frozenset({"device.authorize", "device.exec", "device.release"})

_POLL_SLICE_S = 0.25  # interrupt responsiveness while waiting


class DeviceRequest:
    __slots__ = (
        "answered",
        "created_at",
        "error",
        "event",
        "id",
        "method",
        "params",
        "result",
        "sid",
        "transport",
        "withdrawn",
        "writing",
    )

    def __init__(self, sid: str, method: str, params: dict) -> None:
        self.id = f"drq-{uuid.uuid4().hex[:12]}"
        self.sid = sid
        self.method = method
        self.params = dict(params)
        self.event = threading.Event()
        self.result: Optional[dict] = None
        self.error: Optional[dict] = None
        self.answered = False
        self.created_at = time.time()
        # The pinned connection: only its response settles the request.
        self.transport: Any = None
        # Registered but not yet written; a cancel in that gap parks its
        # reason here so _register can emit the cancel AFTER the frame.
        self.writing = False
        self.withdrawn: Optional[str] = None

    def frame(self) -> dict:
        return {
            "channel": "device",
            "type": "device.request",
            "id": self.id,
            "payload": {
                "id": self.id,
                "method": self.method,
                "params": {**self.params, "session_id": self.sid},
            },
        }


_lock = threading.Lock()
_open: dict[str, DeviceRequest] = {}


def _emit_cancel(req: DeviceRequest, reason: str) -> None:
    """One ``device.cancel`` to the pinned connection, best-effort (the reason
    may be the disconnect itself — a dead socket simply drops it)."""
    frame = {
        "channel": "device",
        "type": "device.cancel",
        "id": req.id,
        "payload": {"id": req.id, "method": req.method, "reason": reason},
    }
    try:
        req.transport.post_frame(frame)
    except Exception:  # noqa: BLE001 — connection already gone
        logger.debug("device.cancel for %s could not be delivered", req.id)


def _register(req: DeviceRequest) -> None:
    """Publish the request, then write its frame — the native
    ``server_requests._register`` dance, with the write marshalled to the
    connection's loop instead of a socket-owned writer."""
    frame = req.frame()
    with _lock:
        req.writing = True
        _open[req.id] = req
    try:
        handle = req.transport.post_frame(frame)
    except Exception as exc:  # noqa: BLE001 — closed connection, dead loop
        with _lock:
            req.writing = False
            still_open = _open.pop(req.id, None) is req
        if still_open:
            req.result, req.answered = None, False
            req.error = {"code": 0, "message": f"connection lost before dispatch: {exc}"}
            req.event.set()
        raise
    else:
        if handle is not None:
            handle.add_done_callback(functools.partial(_write_failed, req))
    finally:
        with _lock:
            req.writing = False
            withdrawn = req.withdrawn
    if withdrawn is not None:
        # cancel() landed between publish and write: its device.cancel follows
        # the frame, never precedes it.
        _emit_cancel(req, withdrawn)


def _write_failed(req: DeviceRequest, future: Any) -> None:
    """A frame write that died after scheduling: settle the wait with an error
    so the caller refuses at once instead of burning the full timeout. No
    cancel can reach that socket."""
    try:
        if future.cancelled():
            error: Optional[BaseException] = None
        else:
            error = future.exception()
    except Exception:  # noqa: BLE001 — exotic future types
        error = None
    if error is None:
        return
    with _lock:
        still_open = _open.pop(req.id, None) is req
        if not still_open:
            return
        req.result, req.answered = None, False
        req.error = {"code": 0, "message": f"connection lost before dispatch: {error}"}
    logger.debug("device request %s write failed: %s", req.id, error)
    req.event.set()


def send(
    method: str,
    sid: str,
    params: dict,
    *,
    timeout: Optional[float],
    transport: Any,
    error_type: Optional[Callable[..., Exception]] = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Optional[dict]:
    """Send one ``device.*`` request pinned to *transport* and block for its
    ``result`` dict.

    ``transport`` is required — device requests are never broadcast. Returns
    ``None`` when the request timed out, was cancelled (interrupt, disconnect),
    or no error type was given for an error answer. An error response raises
    ``error_type(code, message)`` — ``DeviceRequestError`` in the route seam —
    which distinguishes a refusal (4403) from silence. ``timeout``: ``None``
    waits until answered/cancelled, ``0`` returns immediately, ``> 0`` is a
    bounded wait; ``cancelled`` is polled while waiting and withdraws the
    request with one ``device.cancel``.
    """
    if method not in DEVICE_METHODS:
        raise ValueError(f"unknown device request method {method!r}")
    if transport is None:
        raise ValueError("device requests must be pinned to the declaring connection")
    if timeout is not None and timeout < 0:
        raise ValueError("timeout must be >= 0 or None")
    req = DeviceRequest(sid, method, params)
    req.transport = transport
    try:
        _register(req)
    except Exception as exc:  # noqa: BLE001 — closed connection, dead loop
        if error_type is not None:
            raise error_type(0, f"the app is not connected: {exc}") from exc
        raise

    deadline = None if timeout is None else time.monotonic() + timeout
    interrupted = False
    try:
        while True:
            if deadline is None:
                remaining: Optional[float] = None
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
            slice_s = _POLL_SLICE_S if remaining is None else min(_POLL_SLICE_S, remaining)
            if req.event.wait(slice_s):
                break
            if cancelled():
                interrupted = True
                _cancel(req, "interrupted")
                break
    except BaseException:
        # The wait itself died (KeyboardInterrupt, SystemExit, injected
        # error): withdraw the request or it stays open forever.
        with _lock:
            still_open = _open.pop(req.id, None) is req
        if still_open:
            req.result, req.answered = None, False
            req.event.set()
            _emit_cancel(req, "interrupted")
        raise

    with _lock:
        # The verdict is the state committed under the lock, never wait()'s
        # return: a response can land between the deadline and this removal,
        # and settlement already popped it in that case.
        timed_out = _open.pop(req.id, None) is req
        answered, result, error = req.answered, req.result, req.error
    if answered:
        return result
    if error is not None:
        if error_type is not None:
            code = error.get("code")
            raise error_type(code if isinstance(code, int) else 0, str(error.get("message") or "refused"))
        return None
    if timed_out:
        _emit_cancel(req, "timeout")
        return None
    if interrupted:
        return None
    return None


def _cancel(req: DeviceRequest, reason: str) -> bool:
    """Settle one request as withdrawn; returns whether a cancel should be
    emitted (skipped when the frame is still being written — the write side
    emits it right after)."""
    with _lock:
        if _open.pop(req.id, None) is not req:
            return False
        req.result, req.answered = None, False
        if req.writing:
            req.withdrawn = reason
            return False
    req.event.set()
    _emit_cancel(req, reason)
    return True


def cancel(
    sid: Optional[str] = None,
    reason: str = "interrupted",
    *,
    connection: Any = None,
    method: Optional[str] = None,
) -> int:
    """Withdraw open device requests — only *sid*'s, or only *connection*'s
    (socket drain/disconnect), or only *method*'s, or every one when nothing
    is specified (core shutdown). Each withdrawal emits exactly one
    ``device.cancel``; blocked waits return ``None``. Returns the number
    withdrawn.
    """
    with _lock:
        targets = [
            req
            for req in _open.values()
            if (sid is None or req.sid == sid)
            and (connection is None or req.transport is connection)
            and (method is None or req.method == method)
        ]
    return sum(1 for req in targets if _cancel(req, reason))


def resolve_response(connection: Any, envelope: dict) -> bool:
    """Settle an open request from a ``device.response`` received on
    *connection*. False when nothing is waiting for that id, or when the id is
    open but pinned to a DIFFERENT connection (a bystander socket cannot
    answer)."""
    if not isinstance(envelope, dict):
        return False
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    rid = payload.get("id", envelope.get("id"))
    if not isinstance(rid, str):
        return False
    with _lock:
        req = _open.get(rid)
    if req is None:
        logger.debug("device response dropped: request %s no longer open", rid)
        return False
    if req.transport is not connection:
        logger.debug("device response dropped: %s belongs to another connection", rid)
        return False
    error = payload.get("error", envelope.get("error"))
    result = payload.get("result", envelope.get("result"))
    with _lock:
        if _open.get(rid) is not req:
            return True  # settled meanwhile
        # Removing the request and committing its outcome are one settlement:
        # cancel() also settles under this lock, so the first side wins.
        _open.pop(rid, None)
        if error is not None:
            req.result, req.answered = None, False
            req.error = dict(error) if isinstance(error, dict) else {"message": str(error)}
        else:
            req.result = dict(result) if isinstance(result, dict) else {}
            req.answered = True
    if req.error is not None:
        logger.warning(
            "device request %s (%s) answered with error %s: %s",
            rid,
            req.method,
            req.error.get("code"),
            req.error.get("message"),
        )
    req.event.set()
    return True


def connection_closed(connection: Any, reason: str = "disconnected") -> int:
    """The declaring socket went away: withdraw everything pinned to it (one
    ``device.cancel`` each, best-effort — the socket may already be gone)."""
    return cancel(reason=reason, connection=connection)


def open_request_count() -> int:
    """Unanswered ``device.*`` requests across every session (the process is
    waiting on a human consent card and must not be treated as idle)."""
    with _lock:
        return len(_open)


def reset_for_tests() -> None:
    with _lock:
        _open.clear()


__all__ = [
    "DEVICE_METHODS",
    "DeviceRequest",
    "cancel",
    "connection_closed",
    "open_request_count",
    "reset_for_tests",
    "resolve_response",
    "send",
]

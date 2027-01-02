"""Relay device bridge — sticky, withdrawable per-session device routes.

Canonical shape (gateway desktop computer-use pattern): the client declares its
device on connect, the bridge keeps ONE route table — session → declaring
connection — and ``device.*`` requests travel only to that connection. This
module is the relay's declare/withdraw/note_connection/session_route surface,
mirroring ``gateway/user_device_bridge.py``: it drives THE native table (one
table, one ``_lock``, one declare/withdraw path), so ``tools.user_device``'s
dispatch seam finds relay routes exactly like gateway ones via
``binding.route_for_task``.

Owner: the SIDECAR pattern (``tui_gateway/user_device_sidecar.py``). Relay chat
sessions are remote/API-sourced — phone Threads are ``source=phone`` gateway
sessions (``plugin/phone_platform.py`` builds ``Platform("phone")``, and
``Platform.LOCAL`` is the only local source), so the native
``_allows_user_device`` fails closed for them. A synthetic owner with
``allows_unregistered_local_device=True`` opts this process's relay sessions in
exactly the way the TUI sidecar does; ``profile_id`` is a single label because
relay session ids are unique in this process (one owner key).

``RelayDeviceRoute`` duck-types ``SessionDeviceRoute`` (same constructor shape
``note_connection``/``declare`` instantiate, same attribute contract) instead of
subclassing it, so this module imports without the upstream tree on
``sys.path`` — repo convention is lazy upstream imports (see
``tools/registry`` usage across ``plugin/``). Its ``request()`` is the sidecar
variant: withdrawn/connected checks, then a request pinned to the declaring
connection through :mod:`plugin.relay.device_channel`.

Disconnect semantics follow the native rule: a dropped connection does NOT drop
the route — it stays sticky with ``connected() == False``, so a notification or
later turn builds the same tools and refuses until the app is back; ``null`` /
``mode: "off"`` withdraws (same fingerprint, no cache break) and the same
device declaring again un-withdraws it, grants dropped.

Tool-task binding (which makes ``device="user"`` calls resolve): gateway turns
run tool dispatch with ``task_id == session key`` (``gateway/run_turn.py``:
``_turn_task_id = turn_ctx.session_id``; the API-server lane uses
``effective_task_id = session_id``), and relay chat sessions ARE those session
ids (``channels/chat.py`` streams ``/api/sessions/{id}/chat/stream``). So
:func:`note_connection` binds the session's key to its route through
``tools.user_device.binding.bind_turn_route`` right at the note site;
:func:`bind_task` is the hook-shaped alternative for any lane whose task id
differs from the session key (``pre_llm_call``).
"""

from __future__ import annotations

import logging
import os
import threading
from types import MappingProxyType
from typing import Any, Callable, Literal, Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger("hermes_relay.device_bridge")

#: Modes the app offers execution (``off`` withdraws instead).
ENABLED_MODES = frozenset({"ask", "always"})

_ERROR_OFF = "the user turned off Execution on this computer"
_ERROR_DISCONNECTED = "the Hermes Desktop app is not connected"
_ERROR_NO_ANSWER = "the Hermes Desktop app did not answer"


class RelayDeviceDescriptor(BaseModel):
    """The device a relay client declares at auth (``system/auth`` payload
    ``device`` block, or a later ``system/capabilities`` update).

    Mirrors the native ``UserDeviceDescriptor`` wire fields the relay's clients
    send. ``mode`` carries ``off`` inline (the native wire splits it into
    ``UserDeviceOff``); ``connection_id`` is accepted for parity with
    multi-connection clients but defaults to ``""`` (whole-device). Unknown
    keys are refused — a declaration is fail-closed: a typo must not silently
    become "no such device", and withdrawal-relevant extras (``off_profiles``)
    must never be dropped silently either.
    """

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    mode: Literal["ask", "always", "off"]
    # Native restricts os to windows|macos|linux; relay clients also declare
    # phones/tablets, so this is a bounded string instead of a Literal.
    os: str = Field(default="", max_length=64)
    os_version: str = Field(default="", max_length=512)
    arch: str = Field(default="", max_length=32)
    hostname: str = Field(default="", max_length=512)
    username: str = Field(default="", max_length=512)
    home: str = Field(default="", max_length=512)
    shell_available: bool = False
    cwd: str = Field(default="", max_length=512)
    computer_use: bool = False
    app_version: str = Field(default="", max_length=64)
    device_name: str = Field(default="", max_length=512)
    form_factor: str = Field(default="", max_length=64)
    #: The client's saved connection this declaration came over (native parity).
    connection_id: str = Field(default="", max_length=128)


def _dump(descriptor: RelayDeviceDescriptor) -> dict[str, Any]:
    if hasattr(descriptor, "model_dump"):  # pydantic v2
        return descriptor.model_dump()
    return descriptor.dict()  # pragma: no cover — pydantic v1 fallback


class _RelayOwner:
    """Synthetic route-table owner (sidecar pattern): no live-session table,
    and ``allows_unregistered_local_device`` opts remote/API-sourced relay
    sessions past the native local-only gate."""

    profile_id: str = os.environ.get("HERMES_RELAY_PROFILE_LABEL", "hermes-relay")
    sessions: Mapping[str, Any] = MappingProxyType({})
    allows_unregistered_local_device = True


_OWNER = _RelayOwner()


def set_profile_label(label: str) -> None:
    """Set the owner's profile label (native ``_is_off`` judges ``off_profiles``
    against it). One label per process, like the sidecar's fixed owner key."""
    _OWNER.profile_id = str(label or "hermes-relay")


def profile_label() -> str:
    return _OWNER.profile_id


def _native() -> Any:
    # Lazy upstream import (repo convention): gateway.* exists in the host
    # process, not necessarily in a bare plugin test environment.
    import gateway.user_device_bridge as bridge

    return bridge


class RelayDeviceRoute:
    """One relay session's declared device: the ``tools.user_device``
    ``DeviceRoute`` the tools talk to.

    Constructor shape matches ``gateway.user_device_bridge.SessionDeviceRoute``
    because the native ``note_connection`` / ``declare`` instantiate route
    objects as ``route_type(authority, session_id, descriptor, transport)``.
    ``transport`` and ``connection`` are the same declaring connection —
    ``connection`` is the name the device-channel pin uses.
    """

    #: Its owner is synthetic, so requests never name a profile — the app
    #: judges the machine's strictest setting (same as the legacy sidecar).
    names_owner = False

    def __init__(self, authority: Any, session_id: str, descriptor: Mapping[str, Any], transport: Any) -> None:
        from tools.user_device.routes import GrantBook

        self.authority = authority
        self.session_id = str(session_id)
        self.descriptor = dict(descriptor)
        self.transport = transport
        self.connection = transport
        self.grants = GrantBook()
        self.withdrawn = False
        self.device_off = False  # withdrawn because the whole computer went Off

    def withdraw(self, *, device_off: bool = False) -> None:
        self.withdrawn, self.device_off = True, device_off
        self.grants.drop()

    def redeclare(self, descriptor: Mapping[str, Any], transport: Any) -> None:
        """The same device declared again (a mode change, a reconnect, or On
        after Off)."""
        if self.withdrawn:
            self.withdrawn = False
            self.grants.drop()
        self.transport = transport
        self.connection = transport
        self.descriptor = dict(descriptor)

    def connected(self) -> bool:
        declared = getattr(self.transport, "user_device", None)
        return (
            not self.withdrawn
            and self.transport is not None
            and not getattr(self.transport, "closed", False)
            and isinstance(declared, Mapping)
            and declared.get("device_id") == self.descriptor.get("device_id")
        )

    def request(
        self,
        method: str,
        params: dict,
        *,
        timeout: float,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> dict:
        """One ``device.*`` round trip pinned to the declaring connection.

        Withdrawn is refused before anything reaches the app; a lost connection
        is the not-connected refusal. A timeout / cancel / no-answer settles as
        ``outcome_unknown`` (the request reached the app, no verdict came back).
        """
        from tools.user_device.routes import DeviceRequestError

        from . import device_channel

        if self.withdrawn:
            raise DeviceRequestError(0, _ERROR_OFF)
        if not self.connected():
            raise DeviceRequestError(0, _ERROR_DISCONNECTED)
        result = device_channel.send(
            method,
            self.session_id,
            dict(params),
            timeout=timeout,
            transport=self.connection,
            cancelled=cancelled,
            error_type=DeviceRequestError,
        )
        if not isinstance(result, dict):
            raise DeviceRequestError(0, _ERROR_NO_ANSWER, outcome_unknown=True)
        return result


def declare(connection: Any, device: Optional[Mapping[str, Any]]) -> None:
    """``client.capabilities`` equivalent for a relay connection: validate the
    descriptor, record it on *connection*, and move every route whose sticky
    device is this connection (or this device id) through THE native
    declare/withdraw path.

    ``device=None`` (the setting went Off) or ``mode: "off"`` withdraws;
    ``ValueError`` (``pydantic.ValidationError``) propagates for malformed
    declarations — callers at the auth seam log and continue without a device.
    """
    if device is None:
        _native().declare(connection, None)
        return
    if not isinstance(device, Mapping):
        raise ValueError("device declaration must be an object or null")
    descriptor = RelayDeviceDescriptor.model_validate(dict(device))
    _native().declare(connection, _dump(descriptor))


def withdraw(connection: Any) -> None:
    """Withdraw this connection's declared device (``device: null``)."""
    declare(connection, None)


def note_connection(session_id: str, connection: Any) -> None:
    """A connection attached to or submitted in *session_id*: a device-
    declaring one becomes the session's sticky route (native
    ``note_connection`` with this module's route type), and the session's tool
    task key is bound to the route so ``binding.route_for_task`` finds it.

    Safe to call on every chat message: re-noting the same device redeclares
    (grants kept unless it was Off), and rebinding replaces the same key.
    """
    _native().note_connection(_OWNER, session_id, connection, route_type=RelayDeviceRoute)
    route = session_route(session_id)
    if route is None:
        return
    bind_task(session_id, str(session_id))


def session_route(session_id: str) -> Optional[RelayDeviceRoute]:
    """The session's sticky device route, or ``None`` (native
    ``session_route``; releases routes whose session ceased to exist)."""
    route = _native().session_route(_OWNER, session_id)
    return route  # type: ignore[return-value]


def bind_task(session_id: str, task_id: str) -> bool:
    """Bind *task_id*'s ``device="user"`` calls to *session_id*'s route.

    :func:`note_connection` calls this with ``task_id == session_id`` (the
    gateway's tool task key — see module docstring). A ``pre_llm_call`` hook in
    a lane whose task id differs can call it with that id instead.
    """
    route = session_route(session_id)
    if route is None or not task_id:
        return False
    try:
        from tools.user_device.binding import bind_turn_route

        token = bind_turn_route(str(task_id), route)
    except Exception:  # noqa: BLE001 — binding must never break noting
        logger.debug("bind_turn_route failed for %s", task_id, exc_info=True)
        return False
    with _bind_lock:
        _bound[str(task_id)] = token
    return True


def release_session(session_id: str) -> None:
    """A closed/evicted relay session lets go of its route, its tool bindings
    and the connections those hold (native ``release_session_devices``)."""
    with _bind_lock:
        token = _bound.pop(str(session_id), None)
    try:
        from tools.user_device.binding import unbind_turn_route

        unbind_turn_route(token)
    except Exception:  # noqa: BLE001
        logger.debug("unbind_turn_route failed for %s", session_id, exc_info=True)
    _native().release_session_devices(_OWNER, [session_id])


def declares_device(connection: Any) -> bool:
    """True when *connection* declared a device with execution enabled (a
    ``mode: "off"`` declaration offers nothing)."""
    declared = getattr(connection, "user_device", None)
    return isinstance(declared, Mapping) and declared.get("mode") in ENABLED_MODES


_bind_lock = threading.Lock()
_bound: dict[str, Any] = {}


def reset_for_tests() -> None:
    """Drop this module's task bindings (the native route table has no reset;
    tests own its module state)."""
    with _bind_lock:
        _bound.clear()


__all__ = [
    "ENABLED_MODES",
    "RelayDeviceDescriptor",
    "RelayDeviceRoute",
    "bind_task",
    "declare",
    "declares_device",
    "note_connection",
    "profile_label",
    "release_session",
    "reset_for_tests",
    "session_route",
    "set_profile_label",
    "withdraw",
]

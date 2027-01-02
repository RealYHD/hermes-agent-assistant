"""Compat package — the standalone relay lane is retired (Option A).

The relay is served in-process by the Hermes webapp host under
``/api/plugins/hermes-relay/`` (Dashboard transport at
``/api/plugins/hermes-relay/transport``); there is no standalone
``:8767`` server left to run or re-export. New code should use
``plugin.relay`` directly. This package exists only so legacy imports
and packaging/CI references to ``relay_server`` resolve cleanly — see
``relay_server/__main__.py`` for the retired entry point's message.
"""

__all__: list[str] = []

"""Entry point: ``python -m relay_server`` — RETIRED.

The standalone relay lane is gone (Option A): the relay is served
in-process by the Hermes webapp host under ``/api/plugins/hermes-relay/``
and reached through the Dashboard transport at
``/api/plugins/hermes-relay/transport`` (Dashboard ``:9119``). There is no
``:8767`` listener to launch any more, so this module no longer delegates
to ``plugin.relay.server`` — it only exists so legacy
``python -m relay_server`` invocations and packaging/CI references fail
with a clear explanation instead of an ImportError.
"""

from __future__ import annotations

import sys

_MESSAGE = (
    "relay_server: the standalone relay server has been retired.\n"
    "  The relay now runs in-process under the Hermes webapp host and is\n"
    "  reached through the Dashboard transport:\n"
    "    http://127.0.0.1:9119/api/plugins/hermes-relay/transport\n"
    "  (health: .../transport/health). There is no :8767 server to start."
)


def main() -> int:
    print(_MESSAGE, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

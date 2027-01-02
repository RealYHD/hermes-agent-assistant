"""Focused tests for host-side Relay session management commands."""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import MagicMock, patch

from plugin import slash

_INGRESS = "http://127.0.0.1:9119/api/plugins/hermes-relay"


class RelaySlashRevokeTests(unittest.TestCase):
    def test_revoke_requires_token_prefix(self) -> None:
        self.assertIn("at least 4", slash.relay_slash_handler("revoke abc"))

    @patch("plugin.slash.urllib.request.urlopen")
    @patch("plugin.slash._relay_ingress_base", return_value=_INGRESS)
    def test_revoke_uses_ingress_delete(self, _base: MagicMock, urlopen: MagicMock) -> None:
        response = MagicMock()
        response.read.return_value = json.dumps({"ok": True}).encode("utf-8")
        urlopen.return_value.__enter__.return_value = response

        result = slash.relay_slash_handler("revoke abcdef12")

        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "DELETE")
        # Option A: the fallback DELETE rides the dashboard plugin ingress,
        # not the retired standalone :8767 listener.
        self.assertEqual(
            request.full_url,
            f"{_INGRESS}/sessions/abcdef12",
        )
        self.assertEqual(result, "Revoked paired device `abcdef12`.")

    def test_default_ingress_base_is_plugin_prefix(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(slash._relay_ingress_base(), _INGRESS)


if __name__ == "__main__":
    unittest.main()

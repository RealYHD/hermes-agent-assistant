"""Static contract checks for install.sh's Tailscale setup guidance."""

from __future__ import annotations

import unittest
from pathlib import Path


class InstallTailscaleContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.script = (
            Path(__file__).resolve().parents[2] / "install.sh"
        ).read_text(encoding="utf-8")

    def test_auto_enable_uses_dashboard_first_defaults(self) -> None:
        self.assertIn(
            'plugin.relay.tailscale_cli enable >/dev/null 2>&1',
            self.script,
        )
        self.assertNotIn(
            'plugin.relay.tailscale_cli enable --port 8767 --api-port 8642',
            self.script,
        )
        self.assertIn(
            "HTTPS :10443 for local Dashboard :9119, plus optional API :8642",
            self.script,
        )

    def test_installed_shim_marks_direct_relay_as_explicit_legacy(self) -> None:
        self.assertIn(
            "hermes-relay-tailscale enable [--dashboard-listener-port 10443] "
            "[--dashboard-target-port 9119] [--api-port 8642] [--no-api]",
            self.script,
        )
        self.assertIn(
            "hermes-relay-tailscale disable [--dashboard-listener-port 10443] "
            "[--dashboard-target-port 9119] [--api-port 8642] [--no-api]",
            self.script,
        )
        self.assertIn(
            "hermes-relay-tailscale enable --dashboard-listener-port 443  "
            "# advanced override; only when :443 is free",
            self.script,
        )
        # Option A: the enable-side direct-Relay publication is gone; the
        # shim only documents revoking a leftover one.
        self.assertIn(
            "hermes-relay-tailscale disable --port 8767  "
            "# revoke a retired legacy/direct :8767 publication",
            self.script,
        )
        self.assertIn(
            "# (the enable-side --port 8767 publication is gone)",
            self.script,
        )
        self.assertNotIn(
            "hermes-relay-tailscale enable --port 8767",
            self.script,
        )

    def test_completion_summary_does_not_recommend_publication_of_8767(self) -> None:
        remote_access = self.script.split(
            '${C_BOLD}${C_CYAN}Remote access${C_RESET}', 1
        )[1].split(
            '${C_BOLD}${C_CYAN}Self-setup / troubleshoot${C_RESET}', 1
        )[0]
        self.assertIn("HTTPS :10443 → Dashboard :9119 + optional API :8642", remote_access)
        self.assertIn(
            "enable --dashboard-listener-port 443${C_RESET} "
            "${C_DIM}# advanced override; only if :443 is free",
            remote_access,
        )
        # Option A: :8767 publication is retired — the summary may only
        # offer revoking a leftover one, never enabling it.
        self.assertIn(
            "hermes-relay-tailscale disable --port 8767${C_RESET} "
            "${C_DIM}# revoke a retired legacy :8767 publication",
            remote_access,
        )
        self.assertNotIn("enable --port 8767", remote_access)
        self.assertNotIn("publish relay :8767", remote_access.lower())
        self.assertNotIn("--https=9119", remote_access)


if __name__ == "__main__":
    unittest.main()

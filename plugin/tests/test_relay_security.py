"""Tests for runtime relay security toggles and their CLI wrapper."""

from __future__ import annotations

import argparse
import io
import json
import os
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import Any
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from plugin import cli
from plugin.relay.config import RelayConfig
from plugin.relay.server import (
    create_app,
    handle_relay_security_get,
    handle_relay_security_patch,
)


class RelaySecurityRouteTests(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        return create_app(RelayConfig())

    async def test_get_returns_runtime_security_flags(self) -> None:
        resp = await self.client.get("/relay/security")

        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["scope"], "runtime")
        self.assertFalse(body["allow_insecure_api_bearer"])
        self.assertFalse(body["trust_proxy_headers"])

    async def test_patch_toggles_insecure_api_bearer_immediately(self) -> None:
        server = self.app["server"]
        self.assertFalse(server.config.allow_insecure_api_bearer)

        resp = await self.client.patch(
            "/relay/security",
            json={"allow_insecure_api_bearer": True},
        )

        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertTrue(body["allow_insecure_api_bearer"])
        self.assertTrue(server.config.allow_insecure_api_bearer)

        resp = await self.client.patch(
            "/relay/security",
            json={"allow_insecure_api_bearer": False},
        )

        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertFalse(body["allow_insecure_api_bearer"])
        self.assertFalse(server.config.allow_insecure_api_bearer)

    async def test_patch_rejects_missing_field(self) -> None:
        resp = await self.client.patch("/relay/security", json={})

        self.assertEqual(resp.status, 400)
        body = await resp.json()
        self.assertFalse(body["ok"])
        self.assertIn("allow_insecure_api_bearer", body["error"])

    async def test_patch_rejects_non_boolean_field(self) -> None:
        resp = await self.client.patch(
            "/relay/security",
            json={"allow_insecure_api_bearer": "true"},
        )

        self.assertEqual(resp.status, 400)
        body = await resp.json()
        self.assertFalse(body["ok"])
        self.assertIn("boolean", body["error"])


class RelaySecurityNonLoopbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_get_rejects_non_loopback(self) -> None:
        app = create_app(RelayConfig())

        class _Req:
            def __init__(self) -> None:
                self.remote = "10.1.2.3"
                self.app = app

        with self.assertRaises(web.HTTPForbidden):
            await handle_relay_security_get(_Req())  # type: ignore[arg-type]

    async def test_patch_rejects_non_loopback_before_reading_body(self) -> None:
        app = create_app(RelayConfig())

        class _Req:
            def __init__(self) -> None:
                self.remote = "10.1.2.3"
                self.app = app

        with self.assertRaises(web.HTTPForbidden):
            await handle_relay_security_patch(_Req())  # type: ignore[arg-type]


def _args(**overrides: object) -> types.SimpleNamespace:
    defaults: dict[str, object] = {
        "state": "status",
        "host": "127.0.0.1",
        "port": 8767,
        "json": False,
    }
    defaults.update(overrides)
    return types.SimpleNamespace(**defaults)


class RelayInsecureApiKeyCliTests(unittest.TestCase):
    def test_relay_parser_registers_insecure_api_key_command(self) -> None:
        parser = argparse.ArgumentParser()
        cli.register_relay_cli(parser)

        args = parser.parse_args(["insecure-api-key", "on"])

        self.assertEqual(args.state, "on")
        self.assertIs(args.func, cli.relay_insecure_api_key_command)

    def test_status_calls_get_and_prints_state(self) -> None:
        captured: dict[str, object] = {}

        def fake_request(**kwargs):
            captured.update(kwargs)
            return {"ok": True, "allow_insecure_api_bearer": False}

        with patch.object(cli, "_relay_security_request", side_effect=fake_request):
            out = io.StringIO()
            with redirect_stdout(out):
                cli.relay_insecure_api_key_command(_args())

        self.assertIsNone(captured["allow_insecure_api_bearer"])
        self.assertIn("disabled", out.getvalue())

    def test_on_patches_true(self) -> None:
        captured: dict[str, object] = {}

        def fake_request(**kwargs):
            captured.update(kwargs)
            return {"ok": True, "allow_insecure_api_bearer": True}

        with patch.object(cli, "_relay_security_request", side_effect=fake_request):
            out = io.StringIO()
            with redirect_stdout(out):
                cli.relay_insecure_api_key_command(_args(state="on"))

        self.assertIs(captured["allow_insecure_api_bearer"], True)
        self.assertIn("enabled", out.getvalue())
        self.assertIn("off", out.getvalue())

    def test_off_patches_false(self) -> None:
        captured: dict[str, object] = {}

        def fake_request(**kwargs):
            captured.update(kwargs)
            return {"ok": True, "allow_insecure_api_bearer": False}

        with patch.object(cli, "_relay_security_request", side_effect=fake_request):
            out = io.StringIO()
            with redirect_stdout(out):
                cli.relay_insecure_api_key_command(_args(state="off"))

        self.assertIs(captured["allow_insecure_api_bearer"], False)
        self.assertIn("disabled", out.getvalue())

    def test_unreachable_exits_one(self) -> None:
        with patch.object(
            cli,
            "_relay_security_request",
            side_effect=RuntimeError("relay down"),
        ):
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                cli.relay_insecure_api_key_command(_args(state="on"))

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("relay down", err.getvalue())


class _FakeResponse:
    """Minimal context-manager stand-in for urllib's response object."""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def read(self) -> bytes:
        return self._payload


class RelaySecurityIngressRequestTests(unittest.TestCase):
    """The DEFAULT (ingress) target of ``_relay_security_request``.

    The CLI tests above mock this helper wholesale, so under Option A the
    only branch a real ``hermes relay insecure-api-key`` runs — the
    dashboard-plugin-ingress branch (``port is None``) — had zero
    coverage. Upstream's dashboard auth middleware 401s every ``/api/*``
    request outside ``PUBLIC_API_PATHS`` that lacks the session token
    (``X-Hermes-Session-Token``), so the header must be attached on both
    the status GET and the toggle PATCH.
    """

    def test_default_ingress_request_attaches_session_token(self) -> None:
        from plugin.pair import RELAY_PLUGIN_PREFIX, _relay_plugin_http_base

        ingress_url = f"{_relay_plugin_http_base()}{RELAY_PLUGIN_PREFIX}/relay/security"

        for desired in (None, True, False):
            with self.subTest(allow_insecure_api_bearer=desired):
                captured: dict[str, Any] = {}

                def fake_urlopen(req, timeout=None):
                    captured["req"] = req
                    captured["timeout"] = timeout
                    return _FakeResponse(
                        b'{"ok": true, "allow_insecure_api_bearer": false}'
                    )

                with patch(
                    "plugin.pair._session_token_headers",
                    return_value={"X-Hermes-Session-Token": "test-session-token"},
                ), patch("urllib.request.urlopen", side_effect=fake_urlopen):
                    result = cli._relay_security_request(
                        host="127.0.0.1",
                        port=None,
                        allow_insecure_api_bearer=desired,
                    )

                req = captured["req"]
                headers = {k.lower(): v for k, v in req.headers.items()}
                self.assertEqual(
                    headers.get("x-hermes-session-token"),
                    "test-session-token",
                    "ingress request must carry the dashboard session token",
                )
                self.assertEqual(req.full_url, ingress_url)
                self.assertEqual(
                    req.get_method(), "PATCH" if desired is not None else "GET"
                )
                if desired is not None:
                    self.assertEqual(headers.get("content-type"), "application/json")
                    self.assertEqual(
                        json.loads(req.data.decode("utf-8")),
                        {"allow_insecure_api_bearer": desired},
                    )
                self.assertTrue(result["ok"])

    def test_legacy_direct_request_keeps_working_without_token(self) -> None:
        captured: dict[str, Any] = {}

        def fake_urlopen(req, timeout=None):
            captured["req"] = req
            return _FakeResponse(b'{"ok": true, "allow_insecure_api_bearer": true}')

        with patch(
            "plugin.pair._session_token_headers",
            side_effect=AssertionError("legacy direct path must not need the token"),
        ), patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = cli._relay_security_request(
                host="127.0.0.1",
                port=8767,
                allow_insecure_api_bearer=None,
            )

        req = captured["req"]
        self.assertEqual(req.full_url, "http://127.0.0.1:8767/relay/security")
        self.assertNotIn(
            "x-hermes-session-token", {k.lower() for k in req.headers}
        )
        self.assertTrue(result["ok"])


class RelayInsecureApiKeyDefaultOutputTests(unittest.TestCase):
    """Default-mode (port=None) command output and target selection."""

    def test_default_mode_prints_ingress_base_not_none_port(self) -> None:
        from plugin.pair import _relay_plugin_http_base

        def fake_request(**kwargs):
            return {"ok": True, "allow_insecure_api_bearer": True}

        for state in ("status", "on", "off"):
            with self.subTest(state=state):
                # Force the Option A default: no explicit port, no
                # RELAY_PORT legacy opt-in from the ambient environment.
                with patch.dict(os.environ, {"RELAY_PORT": ""}), patch.object(
                    cli, "_relay_security_request", side_effect=fake_request
                ):
                    out = io.StringIO()
                    with redirect_stdout(out):
                        cli.relay_insecure_api_key_command(_args(state=state, port=None))

                text = out.getvalue()
                self.assertNotIn(
                    ":None",
                    text,
                    "default mode must not print a meaningless :None port",
                )
                self.assertIn(_relay_plugin_http_base(), text)
                self.assertIn("enabled", text)

    def test_explicit_port_still_prints_host_and_port(self) -> None:
        def fake_request(**kwargs):
            return {"ok": True, "allow_insecure_api_bearer": False}

        with patch.object(cli, "_relay_security_request", side_effect=fake_request):
            out = io.StringIO()
            with redirect_stdout(out):
                cli.relay_insecure_api_key_command(_args(port=8767))

        self.assertIn("on 127.0.0.1:8767", out.getvalue())


if __name__ == "__main__":
    unittest.main()

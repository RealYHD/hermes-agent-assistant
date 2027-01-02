import sys
from pathlib import Path

import pytest
import responses

# The gateway host runs the plugin with hermes-agent's root on sys.path
# (PYTHONPATH), which is what makes the lazy upstream imports inside
# plugin.relay (hermes_constants, agent.*, hermes_cli.*) resolve. A plain
# `pytest plugin/tests` run does not carry that path, so provider-usage
# tests would fail with ModuleNotFoundError on hosts where the test env
# does not inherit the gateway's PYTHONPATH. Shim it here (appended, so
# repo modules keep priority) and leave everything else untouched.
_UPSTREAM_ROOT = Path.home() / ".hermes" / "hermes-agent"
if (_UPSTREAM_ROOT / "hermes_constants.py").is_file() and str(
    _UPSTREAM_ROOT
) not in sys.path:
    sys.path.append(str(_UPSTREAM_ROOT))


@pytest.fixture
def bridge_url():
    return "http://localhost:8765"


@pytest.fixture(autouse=True)
def mock_env(monkeypatch, bridge_url):
    monkeypatch.setenv("ANDROID_BRIDGE_URL", bridge_url)
    monkeypatch.setenv("ANDROID_BRIDGE_TIMEOUT", "5")


@pytest.fixture
def mock_bridge(bridge_url):
    """Activate responses mock and return the bridge_url for registering mocks."""
    with responses.RequestsMock() as rsps:
        yield rsps, bridge_url

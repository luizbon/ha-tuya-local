import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def allow_localhost_sockets(socket_enabled):
    """The fake device is a real TCP server on 127.0.0.1; everything else stays blocked."""
    from pytest_socket import socket_allow_hosts

    socket_allow_hosts(["127.0.0.1", "::1"], allow_unix_socket=True)
    yield


class _NoWatcher:
    """Entries must not bind the real discovery ports (6666/6667) during tests."""

    def __init__(self, on_device, **_):
        self.on_device = on_device

    async def async_start(self):
        pass

    def stop(self):
        pass


@pytest.fixture(autouse=True)
def no_real_discovery_watcher():
    from unittest.mock import patch

    with patch("custom_components.tuya_lan.DiscoveryWatcher", _NoWatcher):
        yield


@pytest.fixture(autouse=True)
def no_real_broadcasts(monkeypatch):
    """Scans must never send the port 7000 request to the real network from tests."""
    monkeypatch.setattr("custom_components.tuya_lan.discovery.DEFAULT_TARGETS", ())

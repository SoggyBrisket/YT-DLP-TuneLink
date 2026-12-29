import ipaddress

import pytest


@pytest.fixture
def local_wifi(monkeypatch):
    """Lets the PC dial the simulated phone on this machine. No real Wi-Fi is used."""
    from tunelink.wifi import dial

    here = ipaddress.ip_network("127.0.0.1/32")
    monkeypatch.setattr(dial, "HOME_NETWORKS", [*dial.HOME_NETWORKS, here])

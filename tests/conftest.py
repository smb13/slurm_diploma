import socket
from unittest.mock import Mock

import pytest

from app.core.settings import Settings


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unit tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@pytest.fixture
def settings(tmp_path):
    return Settings(
        "mattermost.test", "https", 8065, "admin", "admin@example.org", "admin-test",
        "bot", tmp_path / "secret" / "token", "customer@example.org", "customer-test",
        "support@example.org", "support-test",
    )


@pytest.fixture
def response():
    def make(body=None, status=200, headers=None):
        value = Mock(status_code=status, headers=headers or {})
        value.json.return_value = body
        return value

    return make

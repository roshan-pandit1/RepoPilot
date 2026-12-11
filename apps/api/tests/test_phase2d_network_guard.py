import socket

import pytest

from evaluation import phase2d_network_guard as network_guard


def test_external_dns_and_tcp_are_rejected_before_network_access(monkeypatch):
    monkeypatch.setattr(network_guard, 'guard', lambda: None)
    monkeypatch.setenv('DATABASE_URL', 'postgresql+psycopg://fixture@127.0.0.1:15432/fixture')
    monkeypatch.setenv('REDIS_URL', 'redis://127.0.0.1:16379/0')
    # Record the originals so pytest restores the global socket methods.
    monkeypatch.setattr(socket, 'getaddrinfo', socket.getaddrinfo)
    monkeypatch.setattr(socket.socket, 'connect', socket.socket.connect)
    network_guard.activate()
    with pytest.raises(OSError, match='phase2d_external_network_blocked'):
        socket.getaddrinfo('api.github.com', 443)
    with socket.socket() as sock:
        with pytest.raises(OSError, match='phase2d_external_network_blocked'):
            sock.connect(('1.1.1.1', 443))
    assert network_guard.allowed_endpoint('127.0.0.1', 15432, {15432, 16379})
    assert not network_guard.allowed_endpoint('127.0.0.1', 443, {15432, 16379})

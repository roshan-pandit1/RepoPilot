"""Test-process network guard; this is not an operating-system sandbox."""

import os
import socket
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url
from evaluation.p2c_recovery_guard import guard


def allowed_endpoint(host, port, allowed_ports):
    return host == '127.0.0.1' and type(port) is int and port in allowed_ports


def activate():
    # Validate the exact marked disposable targets before installing the guard.
    guard()
    db = make_url(os.environ['DATABASE_URL'])
    redis = urlsplit(os.environ['REDIS_URL'])
    allowed_ports = {db.port, redis.port}
    original_lookup = socket.getaddrinfo
    original_connect = socket.socket.connect

    def lookup(host, port, *args, **kwargs):
        if not allowed_endpoint(host, int(port), allowed_ports):
            raise OSError('phase2d_external_network_blocked')
        return original_lookup(host, port, *args, **kwargs)

    def connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            if not isinstance(address, tuple) or len(address) < 2 or not allowed_endpoint(
                    address[0], address[1], allowed_ports):
                raise OSError('phase2d_external_network_blocked')
        return original_connect(sock, address)

    socket.getaddrinfo = lookup
    socket.socket.connect = connect

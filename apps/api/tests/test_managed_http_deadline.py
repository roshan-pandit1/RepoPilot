"""Exercise HTTPX sockets on loopback only, without provider credentials or fixture data."""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
import time

import pytest

from app.modules.investigation.openai_provider import (
    MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, REQUEST_DEADLINE_SECONDS, send_once,
)
from app.modules.investigation.report_model import ModelError


@pytest.mark.filterwarnings('error::RuntimeWarning')
@pytest.mark.filterwarnings('error::pytest.PytestUnraisableExceptionWarning')
@pytest.mark.parametrize('mode', ['success', 'cut_upload', 'tls_stall', 'headers_stall', 'drip', 'truncated', 'oversize', '503'])
def test_absolute_http_deadline(mode):
    assert REQUEST_DEADLINE_SECONDS == 30
    received = []
    release = Event()
    body = b'{}' + b' ' * (MAX_REQUEST_BYTES - 2)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle(self):
            self.connection.settimeout(2)
            if mode == 'tls_stall':
                # A TCP connection alone does not complete a TLS handshake.
                received.append(self.connection.recv(1))
                release.wait(3)
                return
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_POST(self):
            if mode == 'cut_upload':
                received.append((self.path, self.rfile.read(1)))
                self.close_connection = True
                return
            received.append((self.path, self.rfile.read(int(self.headers['content-length']))))
            if mode == 'headers_stall':
                release.wait(3)
                return
            self.send_response(503 if mode == '503' else 200)
            size = {'drip': 50, 'truncated': 10, 'oversize': MAX_RESPONSE_BYTES + 1}.get(mode, 2)
            self.send_header('Content-Length', str(size))
            self.send_header('x-request-id', 'controlled')
            self.end_headers()
            if mode == 'drip':
                for _ in range(size):
                    self.wfile.write(b' ')
                    if release.wait(.05):
                        return
            else:
                self.wfile.write(b' ' * size if mode == 'oversize' else b'{}')

    port = int(os.getenv('RP_MANAGED_HTTP_PORT', '0'))
    with ThreadingHTTPServer(('127.0.0.1', port), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        scheme = 'https' if mode == 'tls_stall' else 'http'
        url = f'{scheme}://127.0.0.1:{server.server_port}/v1/responses'
        try:
            start = time.monotonic()
            slow = mode in ('drip', 'headers_stall', 'tls_stall')
            limits = dict(endpoint=url, deadline=start + (.5 if slow else 2), max_bytes=MAX_RESPONSE_BYTES)
            if mode == 'success':
                assert send_once(body, {}, **limits) == ('controlled', b'{}')
            else:
                with pytest.raises(ModelError, match='model_billing_unknown'):
                    send_once(body, {}, **limits)
            if slow:
                assert .45 <= time.monotonic() - start < 2
            if mode == 'tls_stall':
                assert received == [b'\x16']
            else:
                assert received == [('/v1/responses', body[:1] if mode == 'cut_upload' else body)]
        finally:
            release.set()
            server.shutdown()
            thread.join(2)
            assert not thread.is_alive()

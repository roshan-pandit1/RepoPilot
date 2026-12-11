"""Actual Unix-socket HTTP tests with fixed synthetic replies; no Ollama process.

The operator-v2 guard remains MockTransport-only. Direct socket qualification
below uses the older synthetic v1 identity; the worker test uses an explicit
MockTransport-to-socket bridge and is not a real-provider authorization path.
"""
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import socketserver
import stat
import tempfile
from threading import Thread

import httpx
import pytest

from app.domain.models import InvestigationReport, InvestigationReportJob
from app.modules.investigation import controlled_report
from app.modules.investigation.ollama_report_provider import OllamaInvestigationModel, _payload
from app.modules.investigation.report_model import ModelError, ModelUnavailable
from app.modules.investigation.report_worker import process_report
from app.modules.patches.guarded_transport import GuardedPilotTransport
from app.modules.patches.inference_ledger import LedgerError
from test_auth_enrollment import github_auth as github_auth
from test_controlled_local_report import controlled_setup as controlled_setup
from test_held_operator_report import approve, prepare, release
from test_ollama_report_provider import make_guard, request_for


@contextmanager
def socket_path():
    """Optionally use a fixed path in a pre-created owner-only test directory."""
    base = os.environ.get('REPOPILOT_TEST_UNIX_SOCKET_DIR')
    if base is None:
        with tempfile.TemporaryDirectory(prefix='rp4a6-', dir='/tmp') as directory:
            yield str(Path(directory) / 'fixture.sock')
        return
    root = Path(base)
    info = root.lstat()
    if not root.is_absolute() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError('socket test directory must be owner-only and owned by this user')
    path = root / 'fixture.sock'
    if path.exists() or path.is_symlink():
        raise RuntimeError('refusing to replace an existing socket test path')
    yield str(path)


@contextmanager
def controlled_socket(*, mode='success'):
    """Run only the application-owned deterministic responder on a private UDS."""
    fixed_response = controlled_report._controlled_response
    seen = []
    with socket_path() as path:

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do_GET(self):
                self.respond()

            def do_POST(self):
                self.respond()

            def respond(self):
                length = int(self.headers.get('content-length', '0'))
                if length > 16384:
                    self.send_error(413)
                    return
                body = self.rfile.read(length)
                seen.append((self.command, self.path, sha256(body).hexdigest()))
                request = httpx.Request(self.command, 'http://127.0.0.1:11434' + self.path, content=body)
                if mode == 'unavailable' and self.path == '/api/chat':
                    response = httpx.Response(503)
                elif mode == 'invalid' and self.path == '/api/chat':
                    response = httpx.Response(200, json={'error': 'controlled failure'})
                elif mode == 'wrong_tag' and self.path == '/api/tags':
                    response = httpx.Response(200, json={'models': []})
                else:
                    response = fixed_response(request)
                self.send_response(response.status_code)
                self.send_header('Content-Type', response.headers.get('content-type', 'application/json'))
                self.send_header('Content-Length', str(len(response.content)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(response.content)
                self.close_connection = True

        server = socketserver.UnixStreamServer(path, Handler)
        os.chmod(path, 0o600)
        owned_socket = os.lstat(path)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield path, seen
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
            assert not thread.is_alive()
            current = os.lstat(path)
            if ((current.st_dev, current.st_ino) != (owned_socket.st_dev, owned_socket.st_ino)
                    or not stat.S_ISSOCK(current.st_mode) or current.st_uid != os.getuid()):
                raise RuntimeError('refusing to remove an unrecognized socket')
            os.unlink(path)


def socket_guard(tmp_path, path, *, approved=True):
    request = request_for()
    old, ledger, key, _, fitted, _ = make_guard(tmp_path, request, approved=approved)
    identity = old.approved_identity
    body, _ = _payload(fitted)
    inner = httpx.AsyncHTTPTransport(uds=path, trust_env=False, retries=0)
    return request, GuardedPilotTransport(ledger=ledger, identity=identity, frozen_request=body,
        resolve_current_identity=lambda: identity, inner=inner), ledger, key, body


def test_v1_synthetic_adapter_uses_real_private_unix_socket(tmp_path):
    with controlled_socket() as (path, seen):
        request, guard, ledger, key, body = socket_guard(tmp_path, path)
        result = OllamaInvestigationModel(guard).generate(request, timeout_seconds=10)
    assert [row[1] for row in seen] == ['/api/status', '/api/tags', '/api/show', '/api/chat']
    assert seen[-1][2] == sha256(body).hexdigest()
    assert result.input_tokens == result.output_tokens == 0
    assert 'Controlled test response only.' in result.raw_json
    assert ledger.status(key) == 'SUCCEEDED'


@pytest.mark.parametrize(('mode', 'error', 'state', 'chat'), [
    ('unavailable', ModelUnavailable, 'FAILED', True),
    ('invalid', ModelError, 'FAILED', True),
    ('wrong_tag', ModelError, 'APPROVED', False),
])
def test_socket_provider_failure_is_explicit_and_never_falls_back(tmp_path, mode, error, state, chat):
    with controlled_socket(mode=mode) as (path, seen):
        request, guard, ledger, key, _ = socket_guard(tmp_path, path)
        with pytest.raises(error):
            OllamaInvestigationModel(guard).generate(request, timeout_seconds=10)
    assert any(row[1] == '/api/chat' for row in seen) is chat
    assert ledger.status(key) == state


def test_unapproved_socket_attempt_stops_before_chat(tmp_path):
    with controlled_socket() as (path, seen):
        request, guard, ledger, key, _ = socket_guard(tmp_path, path, approved=False)
        with pytest.raises(ModelError, match='model_not_enabled'):
            OllamaInvestigationModel(guard).generate(request, timeout_seconds=10)
    assert all(row[1] != '/api/chat' for row in seen)
    assert ledger.status(key) == 'AWAITING_EXPLICIT_APPROVAL'


def test_operator_v2_rejects_direct_unix_transport(client, factory, controlled_setup):
    parent, _, _ = controlled_setup
    prepared = prepare(client, parent)
    with factory() as db:
        from app.domain.models import InvestigationControlledReportApproval
        identity = db.get(InvestigationControlledReportApproval, prepared['report_job_id']).identity
    with controlled_socket() as (path, seen):
        # The body can be generated solely from the controlled fixture; use the
        # actual scope to avoid mistaking a payload error for the transport gate.
        from app.domain.models import CodeSnapshot, InvestigationJob
        with factory() as db:
            job = db.get(InvestigationJob, parent)
            snapshot = db.get(CodeSnapshot, job.snapshot_id)
            _, body = controlled_report.scope(db, job, snapshot, 'exact_function', job.tenant_id)
        with pytest.raises(LedgerError, match='real_report_transport_not_enabled'):
            GuardedPilotTransport(ledger=None, identity=identity, frozen_request=body,
                resolve_current_identity=lambda: identity,
                inner=httpx.AsyncHTTPTransport(uds=path, trust_env=False, retries=0))
    assert seen == []


def test_controlled_worker_with_explicit_mock_bridge_to_unix_service(
        client, factory, github_auth, controlled_setup, monkeypatch):
    parent, _, ledger_dir = controlled_setup
    prepared = prepare(client, parent)
    approve(ledger_dir, prepared)
    assert release(client, parent, prepared).status_code == 202
    with controlled_socket() as (path, seen):
        async def bridge(request):
            # The v2 guard still wraps exactly MockTransport. This bridge is a
            # test-only forwarding layer to a private Unix socket, never TCP.
            async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=path, trust_env=False),
                                         base_url='http://127.0.0.1:11434', trust_env=False) as session:
                return await session.request(request.method, request.url.path, content=request.content,
                                             headers={'content-type': 'application/json'})
        monkeypatch.setattr(controlled_report, '_controlled_response', bridge)
        process_report(prepared['report_job_id'], factory, github_auth)
    assert [row[1] for row in seen] == ['/api/status', '/api/tags', '/api/show', '/api/chat']
    with factory() as db:
        assert db.get(InvestigationReportJob, prepared['report_job_id']).status == 'completed'
        report = db.query(InvestigationReport).one()
        assert report.context_metadata['execution_mode'] == 'controlled'

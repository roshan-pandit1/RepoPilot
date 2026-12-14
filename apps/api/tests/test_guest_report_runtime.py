"""Fail-closed worker selection and the controlled guest wire contract."""
import asyncio
from hashlib import sha256
import json
import socket

import httpx
import pytest

from app.core.config import Settings, get_settings
from app.domain.models import InvestigationReport, InvestigationReportJob
from app.modules.investigation.guest_report_transport import GuestReportTransport
from app.modules.investigation.report_worker import process_report
from app.modules.patches.inference_ledger import LedgerError, PilotLedger
from test_auth_enrollment import github_auth as github_auth  # noqa: F401
from test_controlled_local_report import controlled_setup as controlled_setup  # noqa: F401
from test_held_operator_report import approve, prepare, release


def test_guest_cannot_activate_without_isolated_controlled_configuration():
    with pytest.raises(ValueError, match='requires controlled'):
        Settings(_env_file=None, investigation_controlled_guest_dir='/tmp/none',
                 investigation_controlled_local_enabled=False)


def test_missing_guest_cannot_fall_back_to_controlled_in_process(
        client, factory, github_auth, controlled_setup, monkeypatch, tmp_path):
    parent, _, ledger_dir = controlled_setup
    monkeypatch.setattr(get_settings(), 'investigation_controlled_guest_dir', str(tmp_path/'missing'))
    prepared = prepare(client, parent)
    assert release(client, parent, prepared).status_code == 409
    approve(ledger_dir, prepared)
    assert release(client, parent, prepared).status_code == 202
    job = prepared['report_job_id']
    process_report(job, factory, github_auth)
    process_report(job, factory, github_auth)
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'failed'
        assert db.query(InvestigationReport).count() == 0
    assert PilotLedger(ledger_dir).status(prepared['approval_key']) == 'APPROVED'


def test_guest_rejects_non_operator_identity(tmp_path):
    with pytest.raises(LedgerError):
        GuestReportTransport(tmp_path, {'version': 'pilot-report-inference-identity-v1'})


@pytest.mark.parametrize('change', ['path', 'kind', 'nonce', 'identity', 'status', 'length', 'eof'])
def test_guest_reply_requires_correct_binding_and_framing(change):
    # Exercise framing independently of the macOS code-signature and live VM checks.
    from types import SimpleNamespace

    class Sink:
        def write(self, _):
            pass

        async def drain(self):
            pass

    async def check():
        reader = asyncio.StreamReader()
        transport = object.__new__(GuestReportTransport)
        transport._closed, transport._step = False, 0
        transport._process = SimpleNamespace(stdin=Sink(), stdout=reader)
        transport._fault = 'none'
        transport._reasoning = False
        transport._response_kind = 'controlled'
        transport._nonce = 'b' * 64
        transport._request_digest = sha256(b'synthetic').hexdigest()
        transport.identity_digest = 'c' * 64
        reply = dict(identity=transport.identity_digest, nonce=transport._nonce, path='/api/status',
                     kind='controlled', status=200, data={})
        if change not in ('length', 'eof'):
            reply[change] = 'unexpected'
        raw = json.dumps(reply).encode()
        size = 98305 if change == 'length' else len(raw)
        reader.feed_data(size.to_bytes(4, 'big') + (raw[:-1] if change == 'eof' else raw))
        reader.feed_eof()
        with pytest.raises(httpx.TransportError):
            await transport.handle_async_request(httpx.Request('GET', 'http://127.0.0.1:11434/api/status'))
    asyncio.run(check())


def test_guest_short_frame_is_rejected(monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'evaluation'))
    from guest_controlled_report import exact
    a, b = socket.socketpair()
    with a, b:
        a.sendall(b'123')
        a.shutdown(socket.SHUT_WR)
        with pytest.raises(EOFError):
            exact(b, 4)


@pytest.mark.parametrize('index,body', [(0, b'abc'), (2, b'{"model":"foreign"}')])
def test_guest_metadata_rejects_unapproved_bodies_before_connecting(monkeypatch, index, body):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'evaluation'))
    from guest_controlled_report import response
    with pytest.raises(ValueError):
        response(index, body, live_metadata=True)


@pytest.mark.parametrize("model", ["qwen2.5-coder:7b", "qwen2.5-coder:1.5b"])
def test_separate_reasoning_release_binds_build_mode_and_claim(model, client, factory, controlled_setup,
                                                              github_auth, monkeypatch, tmp_path):
    from uuid import uuid4

    from app.domain.models import InvestigationControlledReportApproval
    from app.modules.patches.inference_ledger import REASONING_VERSION
    from test_auth_enrollment import csrf
    from test_investigation_reports import report_url

    parent, _, directory = controlled_setup
    cfg = get_settings()
    from app.core.report_profiles import STANDARD, LIGHTWEIGHT, profile_for
    monkeypatch.setattr(cfg, 'investigation_reasoning_model', model)
    endpoint = report_url(parent)
    body = {'action': 'prepare_reasoning', 'case_id': 'exact_function'}
    headers = csrf(client)
    assert client.post(endpoint, headers=headers, json=body).status_code == 409
    monkeypatch.setattr(cfg, 'investigation_reasoning_guest_dir', str(tmp_path/'rehearsal'))
    monkeypatch.setattr(cfg, 'investigation_reasoning_guest_cdhash', 'a'*40)
    monkeypatch.setattr(cfg, 'investigation_reasoning_guest_rehearsal', True)
    result = client.post(endpoint, headers=headers, json=body)
    assert result.status_code == 202
    prepared = result.json()
    assert prepared['provider'] == 'controlled' and prepared['status'] == 'held'
    with factory() as db:
        scope = db.get(InvestigationControlledReportApproval, prepared['report_job_id']).identity
    assert scope['version'] == REASONING_VERSION
    assert (scope['model'], scope['model_sha256']) == (model, profile_for(model).manifest)
    assert scope['supervisor_cdhash'] == 'a'*40 and scope['response_kind'] == 'controlled'
    release_body = {**body, 'action':'release_reasoning', 'request_sha256':prepared['request_sha256']}
    assert client.post(endpoint, headers=headers, json=release_body).status_code == 409
    approve(directory, prepared)
    other = LIGHTWEIGHT if model == STANDARD.model else STANDARD
    monkeypatch.setattr(cfg, 'investigation_reasoning_model', other.model)
    assert client.post(endpoint, headers=headers, json=release_body).status_code == 409
    monkeypatch.setattr(cfg, 'investigation_reasoning_model', model)
    with pytest.raises(LedgerError):
        PilotLedger(directory).prepare({**scope, 'model_sha256': other.manifest})
    assert release(client, parent, prepared).status_code == 409
    monkeypatch.setattr(cfg, 'investigation_reasoning_guest_rehearsal', False)
    assert client.post(endpoint, headers=headers, json=release_body).status_code == 409
    monkeypatch.setattr(cfg, 'investigation_reasoning_guest_rehearsal', True)
    monkeypatch.setattr(cfg, 'investigation_reasoning_guest_cdhash', 'b'*40)
    assert client.post(endpoint, headers=headers, json=release_body).status_code == 409
    monkeypatch.setattr(cfg, 'investigation_reasoning_guest_cdhash', 'a'*40)
    assert client.post(endpoint, headers=headers, json=release_body).status_code == 202
    ledger = PilotLedger(directory)
    with pytest.raises(LedgerError, match='guest_claim_unavailable'):
        ledger.begin_guest_handoff(scope, str(uuid4()))
    token = ledger.claim(scope, request_sha256=prepared['request_sha256'], request_bytes=prepared['request_bytes'])
    ledger.begin_guest_handoff(scope, token)
    with pytest.raises(LedgerError, match='guest_claim_unavailable'):
        ledger.begin_guest_handoff(scope, token)
    another = {**scope, 'report_job_id':str(uuid4()), 'request_sha256':'b'*64}
    key = ledger.prepare(another)
    ledger.approve(key, request_sha256=another['request_sha256'], request_bytes=another['request_bytes'],
                   confirmation=f"APPROVE {key} {another['request_sha256']}")
    with pytest.raises(LedgerError, match='reasoning_case_already_claimed'):
        ledger.claim(another, request_sha256=another['request_sha256'], request_bytes=another['request_bytes'])


@pytest.mark.parametrize('field,value', [('done_reason', 'stop'), ('eval_count', 1), ('model', 'unknown'),
                                        ('message', {'content':'unexpected'})])
def test_load_only_rejects_generation(monkeypatch, field, value):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'evaluation'))
    import guest_model_load as load
    def fixture(port, method, path, body):
        assert port == 1 and method == 'POST' and path == '/api/chat'
        assert body == {'model':load.MODEL, 'stream':False, 'messages':[], 'keep_alive':'30s',
                        'options':{'num_ctx':8192}}
        return {'model':load.MODEL, 'done':True, 'done_reason':'load', field:value}
    monkeypatch.setattr(load, 'exchange', fixture)
    with pytest.raises(ValueError, match='unexpected output'):
        load.transition(1, 'load')


def test_wrong_resident_digest_aborts_load_check(monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'evaluation'))
    import guest_model_load as load
    replies = iter([{'models':[]}, {'model':load.MODEL, 'done':True, 'done_reason':'load'},
                    {'models':[{'name':load.MODEL, 'digest':'wrong'}]}])
    monkeypatch.setattr(load, 'exchange', lambda *args: next(replies))
    with pytest.raises(ValueError, match='resident model identity'):
        load.observe(1)


def test_reasoning_relay_selects_daemon_chat_and_returns_its_failure(monkeypatch):
    """Exercise the real relay dispatch branch with a recording HTTP boundary."""
    import base64
    from pathlib import Path
    import struct

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'evaluation'))
    import guest_controlled_report as guest

    client_sock, guest_sock = socket.socketpair()
    class Listener:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            guest_sock.close()
        def settimeout(self, timeout):
            pass
        def accept(self):
            return guest_sock, (2, 0)

    monkeypatch.setattr(guest.socket, 'VMADDR_CID_HOST', 2, raising=False)
    calls = []
    def boundary(method, path, body, port):
        calls.append((method, path, body, port))
        return (503, {'error':'controlled failure'}) if path == '/api/chat' else (200, {})
    monkeypatch.setattr(guest, 'provider_http', boundary)
    body = b'{"synthetic":"framing check"}'
    digest = sha256(body).hexdigest()
    with client_sock:
        for method, path in guest.ROUTES:
            content = body if path == '/api/chat' else (json.dumps({'model':guest.MODEL}).encode() if path=='/api/show' else b'')
            frame = json.dumps(dict(identity='a'*64, nonce='b'*64, chat_digest=digest, fault='none',
                                    method=method, path=path, body=base64.b64encode(content).decode())).encode()
            client_sock.sendall(struct.pack('!I', len(frame)) + frame)
        guest.serve(live_metadata=True, listener=Listener(), reasoning=True)
        for _ in guest.ROUTES:
            size, = struct.unpack('!I', guest.exact(client_sock, 4))
            last = json.loads(guest.exact(client_sock, size))
    assert calls[-1] == ('POST', '/api/chat', body, 11434)
    assert last['status'] == 503 and last['kind'] == 'ollama' and last['data']['error'] == 'controlled failure'

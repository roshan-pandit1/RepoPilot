"""Authenticated controlled report selection; no actual inference occurs."""
from pathlib import Path
from datetime import timedelta
from hashlib import sha256
import asyncio

import pytest
from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.domain.models import (AuthSession, CodeChunk, InstallationGuard, InvestigationControlledReportApproval,
    InvestigationReport, InvestigationReportJob, InvestigationReportOutbox, Membership, RepositoryGuard, now)
from app.modules.investigation.report_worker import ReportTransientError, process_report
from app.modules.patches.inference_ledger import PilotLedger
from app.workers.dispatcher import dispatch_once
from app.workers.tasks import process_investigation
from test_auth_enrollment import csrf, github_auth as github_auth, sign_in
from test_investigation_evidence import context, stub_retrieval, submit
from test_investigation_reports import report_url
from test_ollama_report_provider import fixture_source


@pytest.fixture
def controlled_setup(client, factory, github_auth, monkeypatch, tmp_path):
    ledger_dir = tmp_path / 'ledger'
    PilotLedger.create(ledger_dir)
    config = get_settings()
    monkeypatch.setattr(config, 'investigation_controlled_local_enabled', True)
    monkeypatch.setattr(config, 'investigation_controlled_ledger_dir', str(ledger_dir))
    snapshot_id, chunk_id = context(client, factory, github_auth)
    with factory.begin() as db:
        chunk = db.get(CodeChunk, chunk_id)
        chunk.start_line, chunk.end_line, chunk.source_text = 1, 4, fixture_source('src/tasks.py')
    prior = github_auth.issue
    github_auth.issue = lambda token, name, number: {
        **prior(token, name, number), 'title': 'process_sync fails',
        'body': 'The named function is involved.', 'labels': [], 'comments': 0}
    github_auth.issue_comments = lambda *args: []
    stub_retrieval(monkeypatch, factory, chunk_id)
    parent_id = submit(client)
    process_investigation(parent_id, factory, github_auth)
    yield parent_id, snapshot_id, ledger_dir


def test_controlled_configuration_cannot_enable_in_production(monkeypatch):
    monkeypatch.setenv('INVESTIGATION_CONTROLLED_LOCAL_ENABLED', 'true')
    monkeypatch.setenv('INVESTIGATION_CONTROLLED_LEDGER_DIR', '/tmp/fixture')
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('DEMO_AUTH_ENABLED', 'false')
    with pytest.raises(ValueError, match='isolated test configuration'):
        Settings()


def test_authenticated_preview_confirm_dispatch_and_reopen(client, factory, github_auth, controlled_setup):
    parent, _, _ = controlled_setup
    preview = {'action': 'preview', 'case_id': 'exact_function'}
    assert client.post(report_url(parent), json=preview).status_code == 403
    result = client.post(report_url(parent), headers=csrf(client), json=preview)
    assert result.status_code == 202
    digest = result.json()['request_sha256']
    assert result.json()['provider'] == 'controlled'
    assert 'no model inference' in result.json()['message']
    bad = {'action': 'confirm', 'case_id': 'exact_function', 'request_sha256': '0' * 64}
    assert client.post(report_url(parent), headers=csrf(client), json=bad).status_code == 409
    confirmed = {**bad, 'request_sha256': digest}
    response = client.post(report_url(parent), headers=csrf(client), json=confirmed)
    assert response.status_code == 202 and response.json()['provider'] == 'controlled'
    job = response.json()['report_job_id']
    assert client.post(report_url(parent), headers=csrf(client), json=confirmed).json()['report_job_id'] == job
    with factory() as db:
        assert db.get(InvestigationControlledReportApproval, job).request_sha256 == digest
        assert db.get(InvestigationReportOutbox, job).status == 'pending'
    sent = []
    dispatch_once(factory, lambda _: None, lambda _: None, lambda _: None, lambda _: None,
                  lambda _: None, sent.append)
    assert sent == [job]
    process_report(job, factory, github_auth)
    process_report(job, factory, github_auth)
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        assert task.status == 'completed' and task.attempts == 1
        assert db.get(InvestigationReportOutbox, job).status == 'processed'
        reports = db.scalars(select(InvestigationReport)).all()
        assert len(reports) == 1 and reports[0].context_metadata['execution_mode'] == 'controlled'
    reopened = client.get(report_url(parent))
    assert reopened.status_code == 200
    assert reopened.json()['report']['context_metadata']['execution_mode'] == 'controlled'
    assert reopened.json()['report']['disclaimer'] == 'Controlled synthetic test response; no model inference was performed.'


def test_missing_ledger_does_not_queue_a_report(client, factory, controlled_setup, monkeypatch, tmp_path):
    parent, _, _ = controlled_setup
    preview = {'action': 'preview', 'case_id': 'exact_function'}
    digest = client.post(report_url(parent), headers=csrf(client), json=preview).json()['request_sha256']
    monkeypatch.setattr(get_settings(), 'investigation_controlled_ledger_dir', str(Path(tmp_path) / 'missing'))
    response = client.post(report_url(parent), headers=csrf(client),
        json={'action': 'confirm', 'case_id': 'exact_function', 'request_sha256': digest})
    assert response.status_code == 503
    with factory() as db:
        assert not db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.investigation_id == parent))


def test_malformed_controlled_request_does_not_silently_select_mock(client, factory, controlled_setup):
    parent, _, _ = controlled_setup
    for body in ({'provider': 'controlled'}, {'action': 'preview'}, {'case_id': 'exact_function'}):
        assert client.post(report_url(parent), headers=csrf(client), json=body).status_code == 422
    with factory() as db:
        assert not db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.investigation_id == parent))


@pytest.mark.parametrize('body', [
    {'provider': 'ollama'}, {'provider': 'OLLAMA'}, {'provider': ' Ollama '},
    {'model': 'qwen2.5-coder:7b'}, {'model': ' qwen2.5-coder:7b '},
])
def test_unavailable_local_provider_request_never_creates_mock(client, factory, controlled_setup, body):
    parent, _, _ = controlled_setup
    result = client.post(report_url(parent), headers=csrf(client), json=body)
    assert result.status_code == 422
    with factory() as db:
        assert not db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.investigation_id == parent))


def test_oversized_and_duplicate_report_request_rejected(client, factory, controlled_setup):
    parent, _, _ = controlled_setup
    assert client.post(report_url(parent), headers=csrf(client), json={'extra': 'x' * 513}).status_code == 413
    assert client.post(report_url(parent), headers={**csrf(client), 'Content-Type': 'application/json'},
        content=b'{"action":"preview","action":"confirm","case_id":"exact_function"}').status_code == 422
    with factory() as db:
        assert not db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.investigation_id == parent))


def test_chunked_body_limit_enforced_before_buffering_all_chunks():
    from fastapi import HTTPException, Request
    from app.modules.investigation.report_routes import bounded_report_body

    chunks = [b'x' * 256, b'x' * 256, b'x', b'not-consumed']
    seen = []
    async def receive():
        chunk = chunks[len(seen)]
        seen.append(chunk)
        return {'type': 'http.request', 'body': chunk, 'more_body': True}
    request = Request({'type': 'http', 'method': 'POST', 'path': '/', 'headers': []}, receive)
    with pytest.raises(HTTPException) as error:
        asyncio.run(bounded_report_body(request))
    assert error.value.status_code == 413 and len(seen) == 3


def _submit_controlled(client, parent):
    preview = {'action': 'preview', 'case_id': 'exact_function'}
    result = client.post(report_url(parent), headers=csrf(client), json=preview)
    assert result.status_code == 202
    confirmed = {'action': 'confirm', 'case_id': 'exact_function',
                 'request_sha256': result.json()['request_sha256']}
    response = client.post(report_url(parent), headers=csrf(client), json=confirmed)
    assert response.status_code == 202
    return response.json()['report_job_id']


def test_malformed_and_changed_issue_are_rejected_before_approval(client, factory, github_auth, controlled_setup):
    parent, _, _ = controlled_setup
    original = github_auth.issue
    preview = {'action': 'preview', 'case_id': 'exact_function'}
    github_auth.issue = lambda *args: {'id': 'not-a-number'}
    assert client.post(report_url(parent), headers=csrf(client), json=preview).status_code == 409
    github_auth.issue = lambda *args: {**original(*args), 'body': 'A different issue body.'}
    assert client.post(report_url(parent), headers=csrf(client), json=preview).status_code == 409
    with factory() as db:
        assert not db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.investigation_id == parent))


def test_missing_approval_never_falls_back_to_mock(client, factory, github_auth, controlled_setup):
    parent, _, _ = controlled_setup
    job = _submit_controlled(client, parent)
    with factory.begin() as db:
        assert db.get(InvestigationReportJob, job).controlled_selection is True
        db.delete(db.get(InvestigationControlledReportApproval, job))
    process_report(job, factory, github_auth)
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        assert task.status == 'failed' and task.error_code == 'model_not_enabled'
        assert db.scalar(select(InvestigationReport)) is None


def test_empty_approval_identity_never_falls_back_to_mock(client, factory, github_auth, controlled_setup):
    parent, _, _ = controlled_setup
    job = _submit_controlled(client, parent)
    with factory.begin() as db:
        db.get(InvestigationControlledReportApproval, job).identity = {}
    process_report(job, factory, github_auth)
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        assert task.status == 'failed' and task.error_code == 'model_not_enabled'
        assert db.scalar(select(InvestigationReport)) is None


@pytest.mark.parametrize('revocation', ['expired', 'installation_guard', 'repository_guard'])
def test_expired_or_revoked_controlled_approval_never_publishes(client, factory, github_auth, controlled_setup, revocation):
    parent, _, _ = controlled_setup
    job = _submit_controlled(client, parent)
    with factory.begin() as db:
        if revocation == 'expired':
            db.get(InvestigationControlledReportApproval, job).expires_at = now() - timedelta(seconds=1)
        elif revocation == 'installation_guard':
            db.get(InstallationGuard, 901).revoked = True
        else:
            db.get(RepositoryGuard, (901, 902)).revoked = True
    process_report(job, factory, github_auth)
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status in ('failed', 'cancelled')
        assert db.scalar(select(InvestigationReport)) is None


@pytest.mark.parametrize('revocation', ['expired', 'deleted', 'identity_changed'])
def test_controlled_approval_revoked_during_response_prevents_publication(
        client, factory, github_auth, controlled_setup, monkeypatch, revocation):
    from app.modules.investigation import controlled_report

    parent, _, _ = controlled_setup
    job = _submit_controlled(client, parent)
    original = controlled_report._controlled_response

    def revoke_after_claim(request):
        response = original(request)
        if request.url.path == '/api/chat':
            with factory.begin() as db:
                approval = db.get(InvestigationControlledReportApproval, job)
                if revocation == 'deleted':
                    db.delete(approval)
                elif revocation == 'expired':
                    approval.expires_at = now() - timedelta(seconds=1)
                else:
                    approval.identity = {**approval.identity, 'case_id': 'no_evidence'}
        return response

    monkeypatch.setattr(controlled_report, '_controlled_response', revoke_after_claim)
    process_report(job, factory, github_auth)
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        assert task.status == 'cancelled' and task.error_code == 'authorization_revoked'
        assert db.scalar(select(InvestigationReport)) is None


@pytest.mark.parametrize('revocation', ['session', 'membership'])
def test_session_or_membership_revocation_blocks_controlled_execution(client, factory, github_auth, controlled_setup, revocation, monkeypatch):
    parent, _, _ = controlled_setup
    job = _submit_controlled(client, parent)
    if revocation == 'session':
        with factory.begin() as db:
            task = db.get(InvestigationReportJob, job)
            db.get(AuthSession, task.session_hash).revoked_at = now()
    else:
        # Active auth rows reference membership; model its disappearance at the
        # query boundary without disabling referential constraints in the test.
        from sqlalchemy.orm import Session
        original_get = Session.get
        def get_without_membership(self, entity, *args, **kwargs):
            return None if entity is Membership else original_get(self, entity, *args, **kwargs)
        monkeypatch.setattr(Session, 'get', get_without_membership)
    process_report(job, factory, github_auth)
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'cancelled'
        assert db.scalar(select(InvestigationReport)) is None


def test_controlled_approval_not_accessible_by_other_github_user(client, factory, github_auth, controlled_setup):
    parent, _, _ = controlled_setup
    job = _submit_controlled(client, parent)
    assert client.post('/v1/auth/logout', headers=csrf(client)).status_code == 200
    github_auth.user_id = github_auth.account_id = 78
    sign_in(client)
    assert client.get(report_url(parent)).status_code == 404
    response = client.post(report_url(parent), headers=csrf(client),
        json={'action': 'preview', 'case_id': 'exact_function'})
    assert response.status_code == 404
    with factory() as db:
        assert db.get(InvestigationControlledReportApproval, job) is not None


def test_invalid_controlled_response_fails_without_report(client, factory, github_auth, controlled_setup, monkeypatch):
    import httpx
    from app.modules.investigation import controlled_report

    parent, _, _ = controlled_setup
    job = _submit_controlled(client, parent)
    original = controlled_report._controlled_response
    def invalid_response(request):
        if request.url.path == '/api/chat':
            return httpx.Response(200, json={'model': 'qwen2.5-coder:7b', 'done': True,
                'done_reason': 'stop', 'prompt_eval_count': 1, 'eval_count': 1,
                'message': {'role': 'assistant', 'content': 'not valid json'}})
        return original(request)
    monkeypatch.setattr(controlled_report, '_controlled_response', invalid_response)
    process_report(job, factory, github_auth)
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        assert task.status == 'failed' and task.error_code == 'model_output_invalid'
        assert db.scalar(select(InvestigationReport)) is None


def test_unavailable_controlled_provider_never_falls_back(client, factory, github_auth, controlled_setup, monkeypatch):
    import httpx
    from app.modules.investigation import controlled_report

    parent, _, _ = controlled_setup
    job = _submit_controlled(client, parent)
    original = controlled_report._controlled_response
    def unavailable(request):
        return httpx.Response(503) if request.url.path == '/api/chat' else original(request)
    monkeypatch.setattr(controlled_report, '_controlled_response', unavailable)
    with pytest.raises(ReportTransientError, match='model_unavailable'):
        process_report(job, factory, github_auth)
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        assert task.status == 'queued' and task.error_code == 'model_unavailable'
        assert db.scalar(select(InvestigationReport)) is None
    # A claimed approval is not retried, even when the broker redelivers.
    process_report(job, factory, github_auth)
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        assert task.status == 'failed' and task.error_code == 'model_not_enabled'
        assert db.scalar(select(InvestigationReport)) is None


def test_ledger_approval_without_committed_job_cannot_be_consumed(client, factory, controlled_setup, monkeypatch):
    from app.modules.investigation import controlled_report
    from app.modules.investigation.report_model import ModelError
    from app.modules.patches.inference_ledger import canonical_identity

    parent, _, ledger_dir = controlled_setup
    preview = {'action': 'preview', 'case_id': 'exact_function'}
    digest = client.post(report_url(parent), headers=csrf(client), json=preview).json()['request_sha256']
    saved = []
    original = controlled_report.approve

    def fail_after_approval(settings, identity):
        original(settings, identity)
        saved.append(identity)
        raise ModelError('model_not_enabled')

    monkeypatch.setattr(controlled_report, 'approve', fail_after_approval)
    response = client.post(report_url(parent), headers=csrf(client),
        json={'action': 'confirm', 'case_id': 'exact_function', 'request_sha256': digest})
    assert response.status_code == 503
    with factory() as db:
        assert not db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.investigation_id == parent))
        assert not db.scalar(select(InvestigationControlledReportApproval))
    assert len(saved) == 1
    key = sha256(canonical_identity(saved[0])).hexdigest()
    assert PilotLedger(ledger_dir).status(key) == 'APPROVED'

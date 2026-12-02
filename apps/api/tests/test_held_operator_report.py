"""Operator-held synthetic jobs use a separate explicit authority and mock transport."""
from datetime import timedelta

import pytest

from app.domain.models import (InstallationGuard, InvestigationControlledReportApproval, InvestigationReport,
    InvestigationReportJob, InvestigationReportOutbox, now)
from app.modules.investigation.report_worker import process_report
from app.modules.patches.inference_ledger import PilotLedger
from app.workers.dispatcher import dispatch_once
from test_auth_enrollment import csrf, github_auth as github_auth, sign_in
from test_controlled_local_report import controlled_setup as controlled_setup
from test_investigation_reports import report_url


def prepare(client, parent):
    response = client.post(report_url(parent), headers=csrf(client),
                           json={'action': 'prepare_operator', 'case_id': 'exact_function'})
    assert response.status_code == 202, response.text
    return response.json()


def release(client, parent, prepared):
    return client.post(report_url(parent), headers=csrf(client), json={'action': 'release_operator',
        'case_id': 'exact_function', 'request_sha256': prepared['request_sha256']})


def approve(ledger_dir, prepared):
    key, digest = prepared['approval_key'], prepared['request_sha256']
    PilotLedger(ledger_dir).approve(key, request_sha256=digest, request_bytes=prepared['request_bytes'],
                                    confirmation=f'APPROVE {key} {digest}')


def test_held_requires_separate_approval_and_dispatches_once(client, factory, github_auth, controlled_setup):
    parent, _, ledger_dir = controlled_setup
    prepared = prepare(client, parent)
    job = prepared['report_job_id']
    assert prepared['status'] == 'held'
    assert prepare(client, parent)['report_job_id'] == job
    assert release(client, parent, prepared).status_code == 409
    sent = []
    dispatch_once(factory, lambda _: None, lambda _: None, lambda _: None, lambda _: None,
                  lambda _: None, sent.append)
    process_report(job, factory, github_auth)
    assert sent == []
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'held'
        assert db.get(InvestigationReportOutbox, job) is None
    approve(ledger_dir, prepared)
    assert release(client, parent, prepared).json()['status'] == 'queued'
    assert release(client, parent, prepared).json()['report_job_id'] == job
    dispatch_once(factory, lambda _: None, lambda _: None, lambda _: None, lambda _: None,
                  lambda _: None, sent.append)
    assert sent == [job]
    process_report(job, factory, github_auth)
    process_report(job, factory, github_auth)
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'completed'
        report = db.query(InvestigationReport).one()
        assert report.context_metadata['execution_mode'] == 'controlled'
    assert client.get(report_url(parent)).json()['report']['provider'] == 'ollama'


def test_expired_approval_does_not_release(client, factory, controlled_setup):
    parent, _, ledger_dir = controlled_setup
    prepared = prepare(client, parent)
    approve(ledger_dir, prepared)
    with factory.begin() as db:
        db.get(InvestigationControlledReportApproval, prepared['report_job_id']).expires_at = now() - timedelta(seconds=1)
    assert release(client, parent, prepared).status_code == 409
    with factory() as db:
        assert db.get(InvestigationReportOutbox, prepared['report_job_id']) is None


@pytest.mark.parametrize('change', ['deleted', 'malformed', 'digest', 'installation'])
def test_removed_changed_or_revoked_approval_never_releases(client, factory, controlled_setup, change):
    parent, _, ledger_dir = controlled_setup
    prepared = prepare(client, parent)
    approve(ledger_dir, prepared)
    with factory.begin() as db:
        approval = db.get(InvestigationControlledReportApproval, prepared['report_job_id'])
        if change == 'deleted':
            db.delete(approval)
        elif change == 'malformed':
            approval.identity = []
        elif change == 'digest':
            approval.request_sha256 = '0' * 64
        else:
            db.get(InstallationGuard, 901).revoked = True
    assert release(client, parent, prepared).status_code in (404, 409)
    with factory() as db:
        assert db.get(InvestigationReportJob, prepared['report_job_id']).status == 'held'
        assert db.get(InvestigationReportOutbox, prepared['report_job_id']) is None


def test_held_creation_requires_csrf(client, factory, controlled_setup):
    parent, _, _ = controlled_setup
    response = client.post(report_url(parent), json={'action': 'prepare_operator', 'case_id': 'exact_function'})
    assert response.status_code == 403
    with factory() as db:
        assert db.query(InvestigationReportJob).count() == 0


def test_other_tenant_cannot_release_held_job(client, factory, github_auth, controlled_setup):
    parent, _, ledger_dir = controlled_setup
    prepared = prepare(client, parent)
    approve(ledger_dir, prepared)
    assert client.post('/v1/auth/logout', headers=csrf(client)).status_code == 200
    github_auth.user_id = github_auth.account_id = 78
    sign_in(client)
    assert release(client, parent, prepared).status_code == 404
    with factory() as db:
        assert db.get(InvestigationReportJob, prepared['report_job_id']).status == 'held'
        assert db.get(InvestigationReportOutbox, prepared['report_job_id']) is None


def test_postgres_concurrent_prepare_and_release_create_one_job_and_outbox(client, factory, github_auth, controlled_setup):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL row locks are required')
    from concurrent.futures import ThreadPoolExecutor

    parent, _, ledger_dir = controlled_setup
    headers = csrf(client)
    payload = {'action': 'prepare_operator', 'case_id': 'exact_function'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(client.post, report_url(parent), headers=headers, json=payload) for _ in range(2)]
        prepared_responses = [future.result(timeout=20) for future in futures]
    assert [response.status_code for response in prepared_responses] == [202, 202]
    prepared = prepared_responses[0].json()
    assert prepared_responses[1].json()['report_job_id'] == prepared['report_job_id']
    with factory() as db:
        assert db.query(InvestigationReportJob).count() == 1
        assert db.query(InvestigationReportOutbox).count() == 0
    approve(ledger_dir, prepared)
    payload = {'action': 'release_operator', 'case_id': 'exact_function',
               'request_sha256': prepared['request_sha256']}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(client.post, report_url(parent), headers=headers, json=payload) for _ in range(2)]
        responses = [future.result(timeout=20) for future in futures]
    assert [response.status_code for response in responses] == [202, 202]
    assert all(response.json()['report_job_id'] == prepared['report_job_id'] for response in responses)
    with factory() as db:
        assert db.query(InvestigationReportJob).count() == 1
        assert db.query(InvestigationReportOutbox).count() == 1

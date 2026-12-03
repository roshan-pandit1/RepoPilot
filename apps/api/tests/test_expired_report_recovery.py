"""Recovery of an expired, never-dispatched controlled report preserves its history."""
from datetime import timedelta

import pytest

from app.domain.models import (InstallationGuard, InvestigationControlledReportApproval, InvestigationReport,
                               InvestigationReportJob, InvestigationReportOutbox, now)
from app.modules.investigation.report_worker import process_report
from app.modules.patches.inference_ledger import PilotLedger
from app.workers.tasks import process_investigation
from test_auth_enrollment import csrf, github_auth as github_auth, sign_in
from test_controlled_local_report import controlled_setup as controlled_setup
from test_held_operator_report import approve, prepare, release
from test_investigation_reports import report_url
from test_investigation_evidence import submit


def abandon(client, parent, headers=None):
    return client.post(report_url(parent), headers=headers if headers is not None else csrf(client),
                       json={'action': 'abandon_expired_operator', 'case_id': 'exact_function'})


def test_expired_held_job_is_cancelled_without_rearming_or_deleting_history(
        client, factory, github_auth, controlled_setup):
    parent, _, ledger_dir = controlled_setup
    prepared = prepare(client, parent)
    approve(ledger_dir, prepared)
    job = prepared['report_job_id']
    with factory.begin() as db:
        approval = db.get(InvestigationControlledReportApproval, job)
        identity_before = approval.identity.copy()
        approval.expires_at = now() - timedelta(seconds=1)
    assert abandon(client, parent).json()['status'] == 'cancelled'
    with factory() as db:
        finished = db.get(InvestigationReportJob, job)
        timestamps = finished.completed_at, finished.updated_at
        assert all(timestamps)
    assert abandon(client, parent).json()['report_job_id'] == job
    assert release(client, parent, prepared).status_code == 409
    process_report(job, factory, github_auth)
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        assert task.status == 'cancelled' and task.error_code == 'approval_expired'
        assert (task.completed_at, task.updated_at) == timestamps
        assert task.attempts == 0
        assert db.get(InvestigationControlledReportApproval, job).identity == identity_before
        assert db.get(InvestigationReportOutbox, job) is None
        assert db.query(InvestigationReport).count() == 0
    # The old ledger entry is never reapproved, replaced, or deleted.
    assert PilotLedger(ledger_dir).status(prepared['approval_key']) == 'APPROVED'


def test_abandon_rejects_unexpired_report_and_missing_csrf(client, factory, controlled_setup):
    parent, _, _ = controlled_setup
    job = prepare(client, parent)['report_job_id']
    assert abandon(client, parent).status_code == 409
    assert abandon(client, parent, headers={}).status_code == 403
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'held'
        assert db.get(InvestigationReportOutbox, job) is None


def test_deliberate_new_investigation_creates_distinct_request_requiring_approval(
        client, factory, github_auth, controlled_setup):
    parent, _, ledger_dir = controlled_setup
    original = prepare(client, parent)
    approve(ledger_dir, original)
    with factory.begin() as db:
        db.get(InvestigationControlledReportApproval, original['report_job_id']).expires_at = now() - timedelta(seconds=1)
    assert abandon(client, parent).status_code == 202
    new_parent = submit(client)
    assert new_parent != parent
    process_investigation(new_parent, factory, github_auth)
    replacement = prepare(client, new_parent)
    assert replacement['report_job_id'] != original['report_job_id']
    assert replacement['request_sha256'] != original['request_sha256']
    assert PilotLedger(ledger_dir).status(replacement['approval_key']) == 'AWAITING_EXPLICIT_APPROVAL'
    assert release(client, new_parent, replacement).status_code == 409
    with factory() as db:
        assert db.get(InvestigationReportJob, original['report_job_id']).status == 'cancelled'
        assert db.get(InvestigationReportJob, replacement['report_job_id']).status == 'held'
        assert db.get(InvestigationReportOutbox, replacement['report_job_id']) is None


def test_revoked_installation_cannot_abandon_expired_job(client, factory, controlled_setup):
    parent, _, _ = controlled_setup
    job = prepare(client, parent)['report_job_id']
    with factory.begin() as db:
        db.get(InvestigationControlledReportApproval, job).expires_at = now() - timedelta(seconds=1)
        db.get(InstallationGuard, 901).revoked = True
    assert abandon(client, parent).status_code == 404
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'held'


def test_other_tenant_cannot_abandon_expired_job(client, factory, github_auth, controlled_setup):
    parent, _, _ = controlled_setup
    job = prepare(client, parent)['report_job_id']
    with factory.begin() as db:
        db.get(InvestigationControlledReportApproval, job).expires_at = now() - timedelta(seconds=1)
    assert client.post('/v1/auth/logout', headers=csrf(client)).status_code == 200
    github_auth.user_id = github_auth.account_id = 78
    sign_in(client)
    assert abandon(client, parent).status_code == 404
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'held'


def test_cancellation_fails_closed_if_held_job_has_an_outbox(client, factory, controlled_setup):
    parent, _, _ = controlled_setup
    job = prepare(client, parent)['report_job_id']
    with factory.begin() as db:
        task = db.get(InvestigationReportJob, job)
        db.get(InvestigationControlledReportApproval, job).expires_at = now() - timedelta(seconds=1)
        db.add(InvestigationReportOutbox(job_id=job, repository_id=task.repository_id, tenant_id=task.tenant_id))
    assert abandon(client, parent).status_code == 409
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'held'
        assert db.get(InvestigationReportOutbox, job) is not None


def test_postgres_concurrent_abandonment_preserves_one_job(client, factory, controlled_setup):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL row locks are required')
    from concurrent.futures import ThreadPoolExecutor

    parent, _, _ = controlled_setup
    job = prepare(client, parent)['report_job_id']
    with factory.begin() as db:
        db.get(InvestigationControlledReportApproval, job).expires_at = now() - timedelta(seconds=1)
    headers = csrf(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = [future.result(timeout=20) for future in
                     [pool.submit(abandon, client, parent, headers) for _ in range(2)]]
    assert [response.status_code for response in responses] == [202, 202]
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'cancelled'
        assert db.query(InvestigationReportJob).count() == 1
        assert db.get(InvestigationReportOutbox, job) is None


def test_postgres_expired_release_racing_abandonment_never_enqueues(client, factory, controlled_setup):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL row locks are required')
    from concurrent.futures import ThreadPoolExecutor

    parent, _, ledger_dir = controlled_setup
    prepared = prepare(client, parent)
    approve(ledger_dir, prepared)
    job = prepared['report_job_id']
    with factory.begin() as db:
        db.get(InvestigationControlledReportApproval, job).expires_at = now() - timedelta(seconds=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        cancelled = pool.submit(abandon, client, parent)
        replayed = pool.submit(release, client, parent, prepared)
        assert cancelled.result(timeout=20).status_code == 202
        assert replayed.result(timeout=20).status_code == 409
    with factory() as db:
        assert db.get(InvestigationReportJob, job).status == 'cancelled'
        assert db.get(InvestigationReportOutbox, job) is None

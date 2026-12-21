"""Baseline observations for the legacy investigation submission route."""
import pytest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from sqlalchemy import func, select

from app.domain.models import InvestigationJob, InvestigationOutbox
from app.workers.tasks import process_investigation
from test_auth_enrollment import csrf, github_auth as github_auth
from test_investigation_jobs import SUBMIT, setup_issue


def test_legacy_immediate_retry_reuses_active_job(client, factory, github_auth):
    setup_issue(client, github_auth, factory)
    headers = {**csrf(client), 'Idempotency-Key': str(uuid4())}
    a = client.post(SUBMIT, headers=headers)
    b = client.post(SUBMIT, headers=headers)
    assert a.status_code == b.status_code == 202
    assert a.json()['job_id'] == b.json()['job_id']
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(InvestigationJob)) == 1
        assert db.scalar(select(func.count()).select_from(InvestigationOutbox)) == 1


def test_legacy_concurrent_retry_reuses_active_job(client, factory, github_auth):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL required')
    setup_issue(client, github_auth, factory)
    headers = {**csrf(client), 'Idempotency-Key': str(uuid4())}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(SUBMIT, headers=headers), range(2)))
    assert [r.status_code for r in responses] == [202, 202]
    assert len({r.json()['job_id'] for r in responses}) == 1
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(InvestigationJob)) == 1
        assert db.scalar(select(func.count()).select_from(InvestigationOutbox)) == 1


def test_lost_response_replay_after_completion_returns_original_job(client, factory, github_auth):
    setup_issue(client, github_auth, factory)
    headers = {**csrf(client), 'Idempotency-Key': str(uuid4())}
    first = client.post(SUBMIT, headers=headers)
    assert first.status_code == 202
    process_investigation(first.json()['job_id'], factory, github_auth)
    with factory() as db:
        assert db.get(InvestigationJob, first.json()['job_id']).status == 'completed'
    replay = client.post(SUBMIT, headers=headers)
    assert replay.status_code == 202
    assert replay.json()['job_id'] == first.json()['job_id']
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(InvestigationJob)) == 1
        assert db.scalar(select(func.count()).select_from(InvestigationOutbox)) == 1

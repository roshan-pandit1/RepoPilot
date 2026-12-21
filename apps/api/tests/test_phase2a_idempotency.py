"""Request identity behavior; run with a disposable PostgreSQL TEST_DATABASE_URL."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select

from app.domain.models import InvestigationJob, InvestigationOutbox, InvestigationRequest
from app.workers.tasks import process_investigation
from test_auth_enrollment import csrf, github_auth as github_auth, sign_in
from test_investigation_jobs import SUBMIT, setup_issue


def keyed(client, key, path=SUBMIT):
    return client.post(path, headers={**csrf(client), 'Idempotency-Key': key})


def test_conflicting_payload_is_rejected_without_new_job(client, factory, github_auth):
    setup_issue(client, github_auth, factory)
    key = str(uuid4())
    assert keyed(client, key).status_code == 202
    assert keyed(client, key, '/v1/repositories/902/issues/6/investigations').status_code == 409
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(InvestigationJob)) == 1
        assert db.scalar(select(func.count()).select_from(InvestigationRequest)) == 1


def test_different_keys_alias_active_job_and_remain_replayable(client, factory, github_auth):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL required')
    setup_issue(client, github_auth, factory)
    keys = [str(uuid4()), str(uuid4())]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda k: keyed(client, k), keys))
    assert [r.status_code for r in responses] == [202, 202]
    first, second = [r.json()['job_id'] for r in responses]
    assert first == second
    process_investigation(first, factory, github_auth)
    assert keyed(client, keys[1]).json()['job_id'] == first
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(InvestigationRequest)) == 2
        assert db.scalar(select(func.count()).select_from(InvestigationOutbox)) == 1


def test_new_key_after_completion_creates_intentional_new_investigation(client, factory, github_auth):
    setup_issue(client, github_auth, factory)
    first = keyed(client, str(uuid4())).json()['job_id']
    process_investigation(first, factory, github_auth)
    second = keyed(client, str(uuid4())).json()['job_id']
    assert first != second
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(InvestigationJob)) == 2
        assert db.scalar(select(func.count()).select_from(InvestigationOutbox)) == 2


def test_failed_job_replay_does_not_automatically_retry(client, factory, github_auth):
    setup_issue(client, github_auth, factory)
    key = str(uuid4())
    first = keyed(client, key).json()['job_id']
    with factory.begin() as db:
        row = db.get(InvestigationJob, first)
        row.status, row.error_code = 'failed', 'synthetic_failure'
    replay = keyed(client, key)
    assert replay.json() == {'job_id': first, 'status': 'failed'}
    assert keyed(client, str(uuid4())).json()['job_id'] != first


@pytest.mark.parametrize('key', ['', 'x', 'x' * 1000, 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA',
                                 '00000000-0000-1000-8000-000000000000'])
def test_invalid_keys_rejected(client, factory, github_auth, key):
    setup_issue(client, github_auth, factory)
    assert keyed(client, key).status_code == 422
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(InvestigationJob)) == 0


def test_replay_rechecks_repository_access_and_session(client, factory, github_auth):
    setup_issue(client, github_auth, factory)
    key = str(uuid4())
    first = keyed(client, key).json()['job_id']
    github_auth.include_repository = False
    assert keyed(client, key).status_code == 404
    github_auth.include_repository = True
    assert keyed(client, key).json()['job_id'] == first
    assert client.post('/v1/auth/logout', headers=csrf(client)).status_code == 200
    assert client.post(SUBMIT, headers={'Idempotency-Key': key}).status_code == 401
    github_auth.user_id = github_auth.account_id = 78
    sign_in(client)
    assert keyed(client, key).status_code == 404


def test_transaction_failure_rolls_back_job_outbox_and_identity(client, factory, github_auth):
    setup_issue(client, github_auth, factory)
    def fail_insert(*args):
        raise RuntimeError('synthetic outbox failure')
    event.listen(InvestigationOutbox, 'before_insert', fail_insert)
    try:
        with pytest.raises(RuntimeError, match='synthetic outbox failure'):
            keyed(client, str(uuid4()))
    finally:
        event.remove(InvestigationOutbox, 'before_insert', fail_insert)
    with factory() as db:
        for model in (InvestigationJob, InvestigationOutbox, InvestigationRequest):
            assert db.scalar(select(func.count()).select_from(model)) == 0


def test_legacy_clients_keep_active_only_behavior(client, factory, github_auth):
    setup_issue(client, github_auth, factory)
    first = client.post(SUBMIT, headers=csrf(client)).json()['job_id']
    assert client.post(SUBMIT, headers=csrf(client)).json()['job_id'] == first
    process_investigation(first, factory, github_auth)
    assert client.post(SUBMIT, headers=csrf(client)).json()['job_id'] != first


def test_same_key_is_independent_for_separate_authorized_tenants(client, factory, github_auth):
    from app.domain.models import CodeSnapshot, Repository

    setup_issue(client, github_auth, factory)
    key = str(uuid4())
    first = keyed(client, key).json()['job_id']
    assert client.post('/v1/auth/logout', headers=csrf(client)).status_code == 200
    github_auth.user_id = github_auth.account_id = 78
    github_auth.installations = lambda token: [{
        'id': 903, 'app_id': 123, 'account': {'id': 78, 'type': 'User', 'login': 'bob'},
        'suspended_at': None, 'permissions': {'contents': 'read', 'pull_requests': 'read'}}]
    github_auth.repositories = lambda token, installation: [
        {'id': 904, 'full_name': 'bob/public', 'private': False}] if installation == 903 else []
    sign_in(client)
    assert client.post('/v1/installations/903/enroll', headers=csrf(client)).status_code == 200
    assert client.post('/v1/installations/903/repositories/904/select', headers=csrf(client)).status_code == 200
    with factory.begin() as db:
        repo = db.get(Repository, 904)
        db.add(CodeSnapshot(id=str(uuid4()), tenant_id=repo.tenant_id, repository_id=904,
                            commit_sha='b' * 40, published=True))
    second = keyed(client, key, '/v1/repositories/904/issues/5/investigations')
    assert second.status_code == 202 and second.json()['job_id'] != first
    assert keyed(client, key).status_code == 404
    with factory() as db:
        rows = db.scalars(select(InvestigationRequest).where(InvestigationRequest.request_key == key)).all()
        assert len(rows) == 2 and len({row.tenant_id for row in rows}) == 2


@pytest.mark.parametrize('same_key', [True, False])
def test_concurrent_separate_sessions_are_serialized(client, factory, github_auth, same_key):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL required')
    from threading import Barrier
    from fastapi.testclient import TestClient
    from app.main import app

    setup_issue(client, github_auth, factory)
    barrier = Barrier(2)
    original = github_auth.issue
    def synchronized_issue(*args):
        barrier.wait(timeout=10)
        return original(*args)
    github_auth.issue = synchronized_issue
    with TestClient(app) as other:
        sign_in(other)
        a = str(uuid4())
        b = a if same_key else str(uuid4())
        first_headers = {**csrf(client), 'Idempotency-Key': a}
        second_headers = {**csrf(other), 'Idempotency-Key': b}
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client.post, SUBMIT, headers=first_headers)
            second = pool.submit(other.post, SUBMIT, headers=second_headers)
            responses = [first.result(), second.result()]
    assert [r.status_code for r in responses] == [202, 202]
    assert len({r.json()['job_id'] for r in responses}) == 1
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(InvestigationJob)) == 1
        assert db.scalar(select(func.count()).select_from(InvestigationOutbox)) == 1
        assert db.scalar(select(func.count()).select_from(InvestigationRequest)) == (1 if same_key else 2)


def test_database_rejects_duplicate_scoped_request_identity(client, factory, github_auth):
    from sqlalchemy.exc import IntegrityError

    setup_issue(client, github_auth, factory)
    key = str(uuid4())
    assert keyed(client, key).status_code == 202
    with factory() as db:
        row = db.scalar(select(InvestigationRequest).where(InvestigationRequest.request_key == key))
        values = dict(tenant_id=row.tenant_id, user_id=row.user_id, request_key=row.request_key,
                      repository_id=row.repository_id, job_id=row.job_id, payload_sha256=row.payload_sha256)
    with factory() as db:
        db.add(InvestigationRequest(**values))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_duplicate_identity_headers_are_rejected(client, factory, github_auth):
    setup_issue(client, github_auth, factory)
    headers = [*csrf(client).items(), ('Idempotency-Key', str(uuid4())), ('Idempotency-Key', str(uuid4()))]
    assert client.post(SUBMIT, headers=headers).status_code == 422
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(InvestigationJob)) == 0

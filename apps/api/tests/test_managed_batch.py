"""Qualification only. No provider operation, report output or reusable approval."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import select, text

from app.domain.models import (InvestigationExperiment, InvestigationProviderTokenCount,
    InvestigationReportJob, InvestigationUsageReservation, InvestigationRealReport, now)
from app.evaluation import managed_batch as batch
from app.evaluation import token_counting as tc
from app.evaluation.disclosure_screen import screen_exact
from app.evaluation.experiment_executor import canonical, digest, prepare_review, write_private
from app.modules.investigation import usage_ledger as ledger
from app.modules.investigation.report_model import ModelError
from test_auth_enrollment import github_auth as github_auth
from test_managed_synthetic_reports import ROOT, setup_case
from test_provider_count_integration import execution_metadata as execution_metadata


def test_proposed_ceiling_does_not_enable_spending():
    assert batch.reviewed_release() is None
    assert ledger.SYNTHETIC_TOTAL_MICROUSD == 100_000
    assert 3 * batch.slot_bound(0) == 155_379
    assert 3 * batch.slot_bound(12_291) == 199_995
    assert 3 * batch.slot_bound(12_292) == 200_001
    assert batch.slot_bound(6782) == 60_000
    assert batch.slot_bound(6783) == 60_001
    with pytest.raises(ModelError, match='budget_exhausted'):
        ledger.require_synthetic_budget(0)
    with pytest.raises(ModelError, match='count_pricing_unverified'):
        batch.slot_bound(None)


@pytest.fixture
def roster(client, factory, github_auth, monkeypatch, tmp_path, execution_metadata):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('Requires a dedicated disposable PostgreSQL cluster')
    jobs, slots = [], []
    for case_id in batch.ORDER:
        _, job, exp, _ = setup_case(case_id, client, factory, github_auth, monkeypatch, shared=True)
        payload, manifest = prepare_review(factory, ROOT, job_id=job, experiment_id=exp)
        assert manifest['fixture_id'] == case_id
        review = tmp_path / case_id
        review.mkdir(mode=0o700)
        write_private(review, payload, manifest)
        screened = screen_exact(ROOT, payload, manifest)
        projection = canonical(tc.count_projection(payload))
        assert digest(projection) == screened['count_sha256']
        with (review / 'count.json').open('xb') as out:
            out.write(projection)
        (review / 'count.json').chmod(0o600)
        with factory() as db:
            tenant = db.get(InvestigationReportJob, job).tenant_id
        jobs.append(dict(job_id=job, experiment_id=exp, tenant_id=tenant, account=tc.FAKE_ACCOUNT,
            project=tc.FAKE_PROJECT, review_directory=review, generation_sha256=manifest['request_sha256'],
            manifest_sha256=screened['manifest_sha256'], expires_at=now() + timedelta(minutes=5),
            max_input_tokens=4096, disclosure_acknowledged=True, pricing_acknowledged=True))
        slots.append(batch.Slot(case_id, job, exp, manifest['request_sha256'], screened['count_sha256'],
                                screened['manifest_sha256']))
    terms = ledger.VerifiedCountFee(policy='test-fee', bound_microusd=1000,
        account_sha256=tc.provider_identity('account', tc.FAKE_ACCOUNT),
        project_sha256=tc.provider_identity('project', tc.FAKE_PROJECT), model=ledger.MODEL,
        generation_policy=ledger.PRICING_POLICY, valid_until=now() + timedelta(minutes=15))
    scope = batch.Scope(factory.kw['bind'].url.database, tenant, terms.account_sha256, terms.project_sha256,
                        terms.policy, terms.bound_microusd, batch.PROPOSED_CEILING, tuple(slots))
    return jobs, batch.Release(scope, slots[0].job_id, (), now() + timedelta(minutes=8)), terms


def test_offline_review_packet_only(roster, factory):
    jobs, release, _ = roster
    assert len({j['job_id'] for j in jobs}) == len({j['experiment_id'] for j in jobs}) == 3
    assert batch.reviewed_release() is None
    assert release.scope.slots[0].fixture_id == 'exact_function'
    with factory() as db:
        assert all(db.get(InvestigationReportJob, j['job_id']).status == 'queued' for j in jobs)
        assert db.scalar(select(InvestigationProviderTokenCount)) is None
        assert db.scalar(select(InvestigationUsageReservation)) is None
        assert db.scalar(select(InvestigationRealReport)) is None


@pytest.fixture
def controlled_terms(roster, monkeypatch, factory):
    jobs, release, terms = roster
    # Only this test process, no credentials or HTTP. The real hooks always reject.
    monkeypatch.setattr(tc, 'require_verified_count_pricing', lambda: terms)
    monkeypatch.setattr(ledger, 'require_verified_actual_pricing', lambda: None)
    monkeypatch.setattr(batch, 'reviewed_release', lambda: release)
    # An otherwise valid test release cannot change the current lower cap.
    with pytest.raises(ModelError, match='budget_exhausted'):
        tc.record_provider_count_approval(factory, ROOT, **jobs[0])
    monkeypatch.setattr(ledger, 'SYNTHETIC_TOTAL_MICROUSD', batch.PROPOSED_CEILING)
    return jobs, release


def test_batch_single_use_and_stop_on_uncertainty(controlled_terms, factory, monkeypatch):
    jobs, release = controlled_terms
    for future in jobs[1:]:
        with pytest.raises(ModelError, match='batch_not_approved'):
            tc.record_provider_count_approval(factory, ROOT, **future)
    barrier = Barrier(2)

    def attempt():
        barrier.wait(timeout=10)
        try:
            return tc.record_provider_count_approval(factory, ROOT, **jobs[0])
        except ModelError as exc:
            return str(exc)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    with factory.begin() as db:
        row = db.scalars(select(InvestigationProviderTokenCount)).one()
        assert sorted(results) == sorted([row.id, 'count_approval_invalid'])
        assert batch.lock_batch(db, row) == 53_003
        assert row.status == 'pending' and row.fee_state == 'reserved'
        # Simulate the persisted send marker, then use the standard interruption handler.
        row.status, row.sent_at = 'sent', now()
    tc._provider_count_uncertain(factory, row.id)
    with pytest.raises(ModelError, match='count_approval_invalid'):
        tc.record_provider_count_approval(factory, ROOT, **jobs[0])
    later = replace(release, current_job=jobs[1]['job_id'], reviewed_receipts=('f' * 64,))
    monkeypatch.setattr(batch, 'reviewed_release', lambda: later)
    with pytest.raises(ModelError, match='batch_stopped'):
        tc.record_provider_count_approval(factory, ROOT, **jobs[1])
    with factory() as db:
        held = db.scalars(select(InvestigationProviderTokenCount)).one()
        assert held.status == held.fee_state == 'uncertain' and held.fee_reserved_microusd == 1000
        assert db.get(InvestigationExperiment, jobs[1]['experiment_id']).mode == 'simulated'
        assert db.scalar(select(InvestigationRealReport)) is None


def test_batch_rejects_scope_drift_and_concurrent_transactions(controlled_terms, factory, monkeypatch):
    jobs, release = controlled_terms
    scope = release.scope
    for expiry in (now() - timedelta(seconds=1), now() + timedelta(minutes=31)):
        with monkeypatch.context() as patch:
            patch.setattr(batch, 'reviewed_release', lambda: replace(release, expires_at=expiry))
            with pytest.raises(ModelError, match='batch_not_approved'):
                tc.record_provider_count_approval(factory, ROOT, **jobs[0])
    for mutation in (replace(scope, database='other'), replace(scope, project_sha256='1' * 64),
                     replace(scope, tenant_id=scope.tenant_id + 1), replace(scope, slots=scope.slots[::-1]),
                     replace(scope, slots=(replace(scope.slots[0], count_sha256='0' * 64), *scope.slots[1:])),
                     replace(scope, ceiling=159_008), replace(scope, ceiling=200_001)):
        with monkeypatch.context() as patch:
            patch.setattr(batch, 'reviewed_release', lambda: replace(release, scope=mutation))
            with pytest.raises(ModelError, match='batch_not_approved|budget_exhausted'):
                tc.record_provider_count_approval(factory, ROOT, **jobs[0])
    with factory.begin() as other:
        assert other.scalar(text('SELECT pg_try_advisory_xact_lock(524246, 1)'))
        with pytest.raises(ModelError, match='batch_busy'):
            tc.record_provider_count_approval(factory, ROOT, **jobs[0])
    with factory() as db:
        assert db.scalar(select(InvestigationProviderTokenCount)) is None
        assert all(db.get(InvestigationExperiment, job['experiment_id']).mode == 'simulated' for job in jobs)


def test_whole_batch_commits_one_slot_at_a_time(controlled_terms, factory, monkeypatch):
    # Isolate the cumulative arithmetic with test-only predecessors. This does not
    # execute any count or model, or create a report. The interruption test above
    # verifies the real predecessor check rejects an uncertain ledger.
    jobs, release = controlled_terms
    prior = ()
    for index, args in enumerate(jobs):
        grant = replace(release, current_job=args['job_id'], reviewed_receipts=prior)
        monkeypatch.setattr(batch, 'reviewed_release', lambda: grant)
        if index:
            with pytest.raises(ModelError, match='batch_stopped'):
                tc.record_provider_count_approval(factory, ROOT, **args)
        with monkeypatch.context() as receipts:
            receipts.setattr(batch, 'completed_receipt', lambda db, count: digest(count.job_id.encode()))
            token = tc.record_provider_count_approval(factory, ROOT, **args)
            with factory.begin() as db:
                row = db.get(InvestigationProviderTokenCount, token)
                assert batch.lock_batch(db, row) == (index + 1) * 53_003
        prior += (digest(args['job_id'].encode()),)
    with factory() as db:
        assert len(db.scalars(select(InvestigationProviderTokenCount)).all()) == 3
        assert db.scalar(select(InvestigationRealReport)) is None


def test_interrupted_registration_rolls_back_both_ledgers(controlled_terms, factory, monkeypatch):
    from sqlalchemy import event
    jobs, _ = controlled_terms

    def abort(*args):
        raise RuntimeError('synthetic rollback')

    event.listen(InvestigationProviderTokenCount, 'after_insert', abort)
    try:
        with pytest.raises(RuntimeError, match='synthetic rollback'):
            tc.record_provider_count_approval(factory, ROOT, **jobs[0])
    finally:
        event.remove(InvestigationProviderTokenCount, 'after_insert', abort)
    with factory() as db:
        assert db.scalar(select(InvestigationProviderTokenCount)) is None
        assert db.get(InvestigationExperiment, jobs[0]['experiment_id']).mode == 'simulated'

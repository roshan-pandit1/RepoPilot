"""Controlled external-provider contract on the three frozen synthetic issue contexts."""
from dataclasses import replace
from functools import partial
import os
from threading import Event
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.domain.models import (CodeChunk, CodeSnapshot, IndexedFile, InvestigationJob, InvestigationRealReport,
    InvestigationReportJob, InvestigationUsageReservation, Repository, now, InvestigationExecutorApproval,
    InvestigationReportOutbox, InvestigationExperiment, InvestigationProviderSelection)
from app.evaluation.disclosure_screen import screen_exact
from app.evaluation.experiment_executor import (canonical, digest, write_private, prepare_review, SYNTHETIC_OUTPUT_LIMIT, SYNTHETIC_REPORT_REPOSITORY,
    approved_fake_model, create_fake_approval, execute_fake, synthetic_report_disclosure)
from app.evaluation.token_counting import (FAKE_ACCOUNT, FAKE_PROJECT, count_projection,
    create_fake_count_approval, run_fake_count)
from app.modules.github.issue_context import build_context
from app.modules.investigation.controlled_report import CASES
from app.modules.investigation.report_model import ModelError, build_package, model_request
from app.modules.investigation.reporting import evidence_inputs
from app.modules.investigation.retrieval import Candidate, fingerprint_chunk
from app.workers.tasks import process_investigation
from test_auth_enrollment import csrf, github_auth as github_auth, sign_in
from test_investigation_evidence import submit
from test_investigation_reports import report_url
from test_real_report_foundation import response
from app.modules.investigation.usage_ledger import GROQ_MODEL, MODEL, experiment_is_eligible

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / 'apps/api/evaluation/fixtures/local-report-v1'


def submit_report(client, parent):
    return client.post(report_url(parent), headers=csrf(client))


def setup_case(case_id, client, factory, github, monkeypatch, *, shared=False, groq=False):
    fixture = json.loads((FIXTURES / 'manifest.json').read_bytes())
    title, body = CASES[case_id]
    name, commit = SYNTHETIC_REPORT_REPOSITORY, fixture['commit_identity']
    issue = {'id': 990, 'number': 5, 'title': title, 'body': body, 'state': 'open', 'labels': [], 'comments': 0,
             'created_at': '2026-01-01T00:00:00Z', 'updated_at': '2026-01-01T00:00:00Z'}
    github.repositories = lambda *args: [{'id': 902, 'full_name': name, 'private': False}]
    github.issue = lambda *args: dict(issue)
    github.issue_comments = lambda *args: []
    reuse = shared and case_id != 'exact_function'
    if not reuse:
        sign_in(client)
        for route in ('/v1/installations/901/enroll', '/v1/installations/901/repositories/902/select'):
            assert client.post(route, headers=csrf(client)).status_code == 200
    candidates = []
    with factory.begin() as db:
        tenant = db.get(Repository, 902).tenant_id
        if reuse:
            snapshot = db.scalars(select(CodeSnapshot).where(CodeSnapshot.repository_id == 902,
                CodeSnapshot.tenant_id == tenant, CodeSnapshot.published.is_(True))).one()
        else:
            snapshot = CodeSnapshot(id=str(uuid4()), tenant_id=tenant, repository_id=902, commit_sha=commit, published=True)
            db.add(snapshot)
            db.flush()
        paths = fixture['cases'][case_id]['paths']
        for entry in fixture['files']:
            if not shared and entry['path'] not in paths:
                continue
            if reuse:
                if entry['path'] in paths:
                    file = db.scalars(select(IndexedFile).where(IndexedFile.snapshot_id == snapshot.id,
                        IndexedFile.path == entry['path'])).one()
                    chunk = db.scalars(select(CodeChunk).where(CodeChunk.file_id == file.id)).one()
                    candidates.append((chunk, file))
                continue
            source = (FIXTURES / entry['path']).read_bytes()
            file = IndexedFile(id=str(uuid4()), snapshot_id=snapshot.id, repository_id=902, tenant_id=tenant,
                               path=entry['path'], content_hash=sha256(source).hexdigest())
            db.add(file)
            db.flush()
            chunk = CodeChunk(id=str(uuid4()), file_id=file.id, repository_id=902, tenant_id=tenant,
                symbol=entry['symbol'], start_line=entry['start_line'], end_line=entry['end_line'], source_text=source.decode())
            db.add(chunk)
            if entry['path'] in paths:
                candidates.append((chunk, file))
    def retrieve(_factory, *, queries, **kwargs):
        q = queries[0]
        return [Candidate(c.id, f.id, f.path, c.symbol, c.start_line, c.end_line, fingerprint_chunk(c, f),
                          q.id, sha256(q.text.encode()).hexdigest(), rank, 0)
                for rank, (c, f) in enumerate(candidates, 1)]
    monkeypatch.setattr('app.modules.investigation.retrieval.retrieve_candidates', retrieve)
    parent = submit(client)
    process_investigation(parent, factory, github)
    # Use the normal authenticated request transaction. Inject only the server-side
    # experiment resolver so this test cannot enable paid background configuration.
    experiment = str(uuid4())
    with factory.begin() as db:
        db.add(InvestigationExperiment(id=experiment, tenant_id=tenant, enabled=True,
            mode='simulated', provider='groq' if groq else 'openai', model=GROQ_MODEL if groq else MODEL,
            budget_microusd=0 if groq else 100_000, investigation_budget_microusd=0 if groq else 60_000, max_input_tokens=4096,
            max_output_tokens=SYNTHETIC_OUTPUT_LIMIT, max_concurrent=1, max_requests=1,
            pricing_checked_at=now(), expires_at=now() + timedelta(minutes=20)))

    def controlled_selection(db, settings, tenant_id):
        selected = db.get(InvestigationExperiment, experiment)
        assert selected.mode == 'simulated' and experiment_is_eligible(selected, tenant_id)
        return selected

    if groq:
        monkeypatch.setattr(get_settings(), 'investigation_provider', 'groq')
        monkeypatch.setattr(get_settings(), 'investigation_experiment_id', experiment)
    with monkeypatch.context() as scoped:
        if not groq:
            scoped.setattr('app.modules.investigation.report_routes._selected_experiment', controlled_selection)
        result = submit_report(client, parent)
        assert result.status_code == 202 and result.json()['provider'] == ('groq' if groq else 'openai')
        if groq:
            assert result.json()['status'] == 'held'
        job = result.json()['report_job_id']
        assert client.post(report_url(parent), headers=csrf(client)).json() == result.json()
    with factory() as db:
        assert db.get(InvestigationProviderSelection, job).experiment_id == experiment
        rows = evidence_inputs(db, db.get(InvestigationJob, parent), db.get(CodeSnapshot, snapshot.id))
    request = model_request(build_package(investigation_id=parent, repository_id=902, issue_id=990, issue_number=5,
        context=build_context(issue, [], 902, name, 5, get_settings()), repository_name=name,
        commit_sha=commit, snapshot_id=snapshot.id, evidence=rows))
    return parent, job, experiment, request


@pytest.mark.parametrize('case_id', list(CASES))
def test_managed_fixture(case_id, client, factory, github_auth, monkeypatch, tmp_path):
    parent, job, experiment, request = setup_case(case_id, client, factory, github_auth, monkeypatch)
    ids = {'experiment_id': experiment, 'job_id': job}
    payload, manifest = synthetic_report_disclosure(ROOT, request, **ids)
    assert manifest['fixture_id'] == case_id
    data = request.untrusted_data
    mismatches = [replace(data, repository_name='other/repository'), replace(data, comments=('extra disclosure',))]
    if data.evidence:
        mismatches.append(replace(data, evidence=(replace(data.evidence[0], excerpt='foreign input'), *data.evidence[1:])))
    for changed in mismatches:
        with pytest.raises(ValueError, match='fixture_mismatch'):
            synthetic_report_disclosure(ROOT, model_request(changed), **ids)
    count_id = reviewed_count(factory, ids, payload, manifest, tmp_path)
    approval = create_fake_approval(factory, **ids, manifest=manifest, expires_at=now() + timedelta(minutes=5))
    calls = []
    respond = controlled_reply(request, payload, manifest, calls)
    def execute():
        execute_fake(factory, root=ROOT, **ids, approval_id=approval, manifest=manifest,
                     transport=httpx.MockTransport(respond), github=github_auth,
                     count_id=count_id, count_account=FAKE_ACCOUNT, count_project=FAKE_PROJECT)
    execute()
    with pytest.raises(ModelError, match='approval_invalid'):
        execute()
    verify_result(factory, client, calls, job, parent, case_id)


def controlled_reply(request, payload, manifest, calls, *, fail=False):
    def respond(req):
        assert json.loads(req.content) == payload and sha256(req.content).hexdigest() == manifest['request_sha256']
        assert payload['reasoning'] == {'effort': 'low'}
        calls.append(req.url.path)
        if fail:
            return httpx.Response(503)
        refs = [{k: getattr(e, k) for k in ('chunk_id', 'snapshot_id', 'commit_sha', 'start_line', 'end_line')}
                for e in request.untrusted_data.evidence]
        draft = {'summary': 'Controlled managed fixture response.', 'hypotheses': [{
            'title': 'Inspect the selected area', 'explanation': 'The cause is uncertain.', 'observations': [],
            'missing_or_contradictory': ['Runtime context is missing.'], 'evidence': refs,
            'contradictory_evidence': []}] if refs else [], 'missing_evidence': ['Runtime context is missing.'],
            'next_steps': ['Review the fixture.'], 'warnings': ['Synthetic response.']}
        return response(json.dumps(draft))
    return respond


def verify_result(factory, client, calls, job, parent, case_id):
    assert calls == ['/v1/responses']
    with factory() as db:
        assert len(db.scalars(select(InvestigationRealReport).where(InvestigationRealReport.report_job_id == job)).all()) == 1
        usage = db.scalar(select(InvestigationUsageReservation).where(InvestigationUsageReservation.job_id == job))
        assert usage.max_input_tokens == 4096 and usage.reserved_microusd > 0
        assert db.get(InvestigationReportJob, job).status == 'completed'
    envelope = client.get(report_url(parent)).json()
    assert envelope['status'] == 'completed' and envelope['report']['managed_execution_mode'] == 'simulated'
    assert (envelope['report']['provider'], envelope['report']['model']) == ('openai', MODEL)
    assert bool(envelope['report']['hypotheses']) == (case_id != 'no_evidence')
    assert client.get(report_url(parent)).json() == envelope


def reviewed_count(factory, ids, payload, manifest, tmp_path):
    assert prepare_review(factory, ROOT, **ids) == (payload, manifest)
    reviewed = screen_exact(ROOT, payload, manifest)
    private = tmp_path / 'review'
    private.mkdir(mode=0o700)
    write_private(private, payload, manifest)
    with factory() as db:
        tenant = db.get(InvestigationReportJob, ids['job_id']).tenant_id
    binding = dict(**ids, tenant_id=tenant, account=FAKE_ACCOUNT, project=FAKE_PROJECT)
    count_id = create_fake_count_approval(factory, ROOT, **binding, review_directory=private,
        generation_sha256=manifest['request_sha256'], manifest_sha256=digest(canonical(manifest)),
        expires_at=now() + timedelta(minutes=10), acknowledge_count_disclosure=True, max_input_tokens=4096)

    def count(req):
        assert req.content == canonical(count_projection(payload))
        assert digest(req.content) == reviewed['count_sha256']
        assert 'max_output_tokens' not in json.loads(req.content)
        return httpx.Response(200, json={'object': 'response.input_tokens', 'input_tokens': 1200})

    args = dict(**binding, count_id=count_id, snapshot_id=manifest['snapshot_id'], transport=httpx.MockTransport(count))
    assert run_fake_count(factory, ROOT, **args) == 1200
    with pytest.raises(ModelError, match='count_approval_invalid'):
        run_fake_count(factory, ROOT, **args)
    return count_id


@pytest.mark.parametrize('case_id', [*CASES, 'provider_error'])
def test_managed_delivery(case_id, client, factory, github_auth, monkeypatch, tmp_path):
    """Opt-in dedicated Redis. Only inject dependencies at the real report task boundary."""
    from app.modules.investigation import report_worker
    if not os.environ.get('REPOPILOT_MANAGED_REDIS_SOCKET'):
        pytest.skip('Managed queue qualification requires a private disposable Redis socket')

    fail = case_id == 'provider_error'
    parent, job, experiment, request = setup_case('exact_function' if fail else case_id, client,
                                                  factory, github_auth, monkeypatch)
    ids = {'experiment_id': experiment, 'job_id': job}
    payload, manifest = synthetic_report_disclosure(ROOT, request, **ids)
    count_id = reviewed_count(factory, ids, payload, manifest, tmp_path)
    approval = create_fake_approval(factory, **ids, manifest=manifest, expires_at=now() + timedelta(minutes=5))
    calls, receipts = [], []
    model = approved_fake_model(factory, root=ROOT, **ids, approval_id=approval, manifest=manifest,
        count_id=count_id, count_account=FAKE_ACCOUNT, count_project=FAKE_PROJECT,
        transport=httpx.MockTransport(controlled_reply(request, payload, manifest, calls, fail=fail)))
    monkeypatch.setattr(report_worker, 'process_report', partial(report_worker.process_report,
                        factory=factory, github=github_auth, model=model))
    with factory() as db:
        assert db.get(InvestigationReportOutbox, job).status == 'pending'
        assert db.get(InvestigationExecutorApproval, approval).state == 'ready'
    deliver_twice(factory, job, receipts)
    assert receipts == ['SUCCESS', 'SUCCESS'] and calls == ['/v1/responses']
    with factory() as db:
        event = db.get(InvestigationReportOutbox, job)
        assert event.status == 'processed' and event.attempts == 1
        assert db.get(InvestigationExecutorApproval, approval).state == 'consumed'
        assert db.get(InvestigationReportJob, job).attempts == 1
        usage = db.scalar(select(InvestigationUsageReservation).where(InvestigationUsageReservation.job_id == job))
        assert usage.mode == 'simulated' and usage.state == ('uncertain' if fail else 'known')
        assert usage.reserved_microusd == 42_804
        if fail:
            assert usage.accounted_microusd is None and db.scalar(select(InvestigationRealReport)) is None
        else:
            assert usage.accounted_microusd == 11_550
    if fail:
        envelope = client.get(report_url(parent)).json()
        assert envelope['status'] == 'failed' and envelope['error_code'] == 'model_billing_unknown'
    else:
        verify_result(factory, client, calls, job, parent, case_id)


@pytest.mark.parametrize('case_id', list(CASES))
def test_batch_denied_before_disclosing_even_with_zero_count_fee(case_id, client, factory,
                                                                 github_auth, monkeypatch, tmp_path):
    from app.evaluation import token_counting
    from app.domain.models import InvestigationProviderTokenCount
    from app.modules.investigation.usage_ledger import PRICING_POLICY, VerifiedCountFee

    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL approval transaction required')
    _, job, experiment, request = setup_case(case_id, client, factory, github_auth, monkeypatch)
    ids = {'experiment_id': experiment, 'job_id': job}
    payload, manifest = synthetic_report_disclosure(ROOT, request, **ids)
    private = tmp_path / 'external-review'
    private.mkdir(mode=0o700)
    write_private(private, payload, manifest)
    with factory() as db:
        tenant = db.get(InvestigationReportJob, job).tenant_id
    kwargs = dict(**ids, tenant_id=tenant, account=FAKE_ACCOUNT, project=FAKE_PROJECT, review_directory=private,
                  generation_sha256=manifest['request_sha256'], manifest_sha256=digest(canonical(manifest)),
                  expires_at=now() + timedelta(minutes=10), max_input_tokens=4096,
                  disclosure_acknowledged=True, pricing_acknowledged=True)
    with pytest.raises(ModelError, match='count_pricing_unverified'):
        token_counting.record_provider_count_approval(factory, ROOT, **kwargs)
    zero = VerifiedCountFee(policy='synthetic-fee-only', bound_microusd=0,
        account_sha256=token_counting.provider_identity('account', FAKE_ACCOUNT),
        project_sha256=token_counting.provider_identity('project', FAKE_PROJECT),
        model=MODEL, generation_policy=PRICING_POLICY, valid_until=now() + timedelta(minutes=15))
    monkeypatch.setattr(token_counting, 'require_verified_count_pricing', lambda: zero)
    with pytest.raises(ModelError, match='budget_exhausted'):
        token_counting.record_provider_count_approval(factory, ROOT, **kwargs)
    with factory() as db:
        assert db.get(InvestigationExperiment, experiment).mode == 'simulated'
        assert db.scalar(select(InvestigationProviderTokenCount)) is None
        assert db.scalar(select(InvestigationExecutorApproval)) is None
        assert db.scalar(select(InvestigationUsageReservation)) is None


def deliver_twice(factory, job, receipts, *, scoped=False):
    from celery.contrib.testing.worker import start_worker
    from celery.signals import task_postrun
    from redis import Redis
    from app.workers.dispatcher import dispatch_once
    from app.workers.tasks import celery, generate_mock_report

    fixture = os.environ.get('REPOPILOT_MANAGED_REDIS_SOCKET')
    if not fixture:
        pytest.skip('Managed queue qualification requires a private disposable Redis socket')
    path = Path(fixture)
    assert path.is_absolute() and path.is_socket() and path.stat().st_uid == os.getuid()
    assert not path.parent.stat().st_mode & 0o077 and path.parent.stat().st_uid == os.getuid()
    assert celery.conf.broker_url == 'redis+socket://' + fixture and not celery.conf.task_always_eager
    assert factory.kw['bind'].dialect.name == 'postgresql'
    redis = Redis(unix_socket_path=fixture, socket_timeout=2)
    assert redis.info('server')['process_id'] == int(os.environ['REPOPILOT_MANAGED_REDIS_PID'])
    assert redis.llen('celery') == 0

    # Enrollment also schedules a repository sync. Only the report may reach this broker.
    if scoped:
        from app.domain.models import SyncJob
        from evaluation.groq_confirmation import dispatch_approved_report

        def pending_sync():
            with factory() as db:
                return db.execute(select(SyncJob.id, SyncJob.status, SyncJob.attempts, SyncJob.next_dispatch_at)).one()

        original = pending_sync()
        assert original.status == 'pending' and original.attempts == 0
        dispatch_approved_report(factory, job, lambda key: generate_mock_report.apply_async(
            args=[key], task_id=key, retry=False))
        assert pending_sync() == original
    else:
        sync_jobs = []
        dispatch_once(factory, publish_sync=sync_jobs.append)
        assert len(sync_jobs) == 1
    assert redis.llen('celery') == 1
    message = json.loads(redis.lindex('celery', 0))
    assert message['headers']['id'] == job and message['headers']['task'] == generate_mock_report.name
    done = Event()

    def observed(sender, task_id, state, **kwargs):
        if sender.name == generate_mock_report.name and task_id == job:
            receipts.append(state)
            done.set()

    task_postrun.connect(observed, weak=False)
    try:
        with start_worker(celery, pool='solo', concurrency=1, perform_ping_check=False, shutdown_timeout=10):
            assert done.wait(12)
            done.clear()
            generate_mock_report.apply_async(args=[job], task_id=job, retry=False)
            assert done.wait(12)
    finally:
        task_postrun.disconnect(observed)
        redis.close()

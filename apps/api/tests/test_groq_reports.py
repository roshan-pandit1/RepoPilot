"""No provider connections. Simulated adapter, real report ledger and queue."""
from datetime import timedelta
from functools import partial
import json
import os
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.domain.models import (InvestigationEvidenceManifest, InvestigationExperiment, InvestigationExecutorApproval, InvestigationReportJob,
    InvestigationRealReport, InvestigationReportOutbox, InvestigationUsageReservation, now)
from app.evaluation.experiment_executor import canonical, digest, prepare_review, write_private
from app.evaluation.groq_approval import _binding, release_groq
from app.modules.investigation import report_worker
from app.modules.investigation.groq_provider import (
    ENDPOINT, GROQ_MODEL, ROOT, GroqInvestigationModel, groq_disclosure, parse_chat, worker_secret)
from app.modules.investigation.report_diagnostics import capture_report_metrics
from app.modules.investigation.report_model import ModelError, validate_draft
from test_auth_enrollment import github_auth as github_auth
from test_investigation_reports import report_url
from test_managed_synthetic_reports import deliver_twice, setup_case
from test_provider_count_integration import execution_metadata as execution_metadata


def response(content):
    return {'object': 'chat.completion', 'model': GROQ_MODEL,
            'choices': [{'index': 0, 'finish_reason': 'stop',
                         'message': {'role': 'assistant', 'content': content}}],
            'usage': {'prompt_tokens': 1000, 'completion_tokens': 250, 'total_tokens': 1250,
                      'completion_tokens_details': {'reasoning_tokens': 75}}}


@pytest.mark.parametrize('failure', ['wrong_model', 'tool', 'reasoning', 'error', 'duplicate', 'usage',
                                     'input', 'output', 'boolean', 'choices', 'secret'])
def test_invalid_envelopes(failure):
    data = response('{}')
    message, usage = data['choices'][0]['message'], data['usage']
    if failure == 'wrong_model':
        data['model'] = 'other'
    if failure == 'tool':
        message['tool_calls'] = [{}]
    if failure == 'reasoning':
        message['reasoning'] = 'not for display'
    if failure == 'error':
        data['error'] = {'message': 'untrusted'}
    if failure == 'choices':
        data['choices'] *= 2
    if failure == 'usage':
        usage['completion_tokens_details']['reasoning_tokens'] = 251
    if failure == 'boolean':
        usage.update(prompt_tokens=True, total_tokens=251)
    if failure == 'input':
        usage.update(prompt_tokens=4097, total_tokens=4347)
    if failure == 'output':
        usage.update(completion_tokens=1025, total_tokens=2025)
    if failure == 'secret':
        message['content'] = 'gsk_' + 'x' * 32
    raw = canonical(data)
    if failure == 'duplicate':
        raw = b'{"model":"other",' + raw[1:]
    with pytest.raises(ModelError):
        parse_chat(raw)


def test_no_credential_fallback_or_unbudgeted_operation(monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    monkeypatch.setenv('OPENAI_API_KEY', 'unused')
    with pytest.raises(ModelError, match='model_not_enabled'):
        worker_secret()
    monkeypatch.setenv('GROQ_API_KEY', 'gsk_' + 'x' * 32)
    assert 'gsk_' not in repr(worker_secret())
    with pytest.raises(ModelError, match='ledger_required'):
        GroqInvestigationModel().generate(None, timeout_seconds=30)
    monkeypatch.setenv('GROQ_API_KEY', 'gsk_' + 'x' * 32 + '\n')
    with pytest.raises(ModelError, match='model_not_enabled'):
        worker_secret()


def stage(case, client, factory, github, monkeypatch):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('Requires the isolated PostgreSQL executor')
    parent, job, exp, request = setup_case(case, client, factory, github, monkeypatch, groq=True)
    ids = dict(job_id=job, experiment_id=exp)
    body, review = prepare_review(factory, ROOT, **ids, groq=True, expected_status='held')
    expected, unbound = groq_disclosure(ROOT, request, **ids)
    assert body == expected and review == {**unbound, 'evidence_binding': review['evidence_binding']}
    assert len(review['evidence_binding']['fingerprints']) == len(review['evidence'])
    assert review['fixture_id'] == case and review['request_sha256'] == digest(canonical(body))
    assert review['version'] == 'groq-synthetic-review-v2'
    assert 'Each text 1-140 nonblank chars' in body['messages'][0]['content']
    fields = body['response_format']['json_schema']['schema']['$defs']['Reference']['properties']
    if review['evidence']:
        assert fields['chunk_id']['enum'] == [item['chunk_id'] for item in review['evidence']]
        assert fields['snapshot_id']['enum'] == [review['snapshot_id']]
        assert fields['commit_sha']['enum'] == [review['source_commit']]
        assert 'Cite exact ranges' in body['messages'][0]['content']
    else:
        assert 'No hypotheses' in body['messages'][0]['content']
        assert all('enum' not in node for node in fields.values())
    if case == 'exact_function':
        # The frozen fixture uses fixed-length IDs. The operator independently
        # recomputes and pins the Harmony bound before each real approval.
        assert len(canonical(body)) + 372 <= 4096
    assert client.get(report_url(parent)).json()['approval_state'] == 'pending'
    with factory() as db:
        assert db.get(InvestigationReportOutbox, job) is None
        tenant = db.get(InvestigationReportJob, job).tenant_id
    args = dict(**ids, tenant_id=tenant, expires_at=now() + timedelta(minutes=5), simulated=True,
                request_sha256=review['request_sha256'], manifest_sha256=digest(canonical(review)))
    return parent, args, body, review


def test_groq_rejected_approvals_and_limits(client, factory, github_auth, monkeypatch, execution_metadata):
    _, args, _, _ = stage('exact_function', client, factory, github_auth, monkeypatch)
    for change in [dict(request_sha256='0' * 64), dict(manifest_sha256='0' * 64),
                   dict(expires_at=now()), dict(tenant_id=args['tenant_id'] + 1), dict(simulated=False)]:
        with pytest.raises(ModelError):
            release_groq(factory, **(args | change))
    with factory.begin() as db:
        exp = db.get(InvestigationExperiment, args['experiment_id'])
        for field, value in [('budget_microusd', 1), ('max_requests', 2), ('model', 'gpt-5.6-terra')]:
            with pytest.raises(IntegrityError), db.begin_nested():
                setattr(exp, field, value)
                db.flush()
        exp.mode = 'actual'
    monkeypatch.setattr(get_settings(), 'investigation_real_enabled', True)
    monkeypatch.delenv('REPOPILOT_GROQ_REVIEW', raising=False)
    with pytest.raises(ModelError, match='approval_invalid'):
        release_groq(factory, **(args | dict(simulated=False)))
    with factory() as db:
        assert db.get(InvestigationReportJob, args['job_id']).status == 'held'
        assert db.scalar(select(InvestigationExecutorApproval)) is None
        assert db.scalar(select(InvestigationReportOutbox)) is None


@pytest.mark.parametrize('case_id', ['interactive', 'exact_function', 'ambiguous', 'no_evidence', 'provider_error',
                                     'invalid_citation', 'invalid_draft', 'expired', 'revoked', 'evidence_changed', 'missing'])
def test_groq_delivery(case_id, client, factory, github_auth, monkeypatch, tmp_path, execution_metadata):
    if not os.environ.get('REPOPILOT_MANAGED_REDIS_SOCKET'):
        pytest.skip('Requires isolated Redis and PostgreSQL')
    case = case_id if case_id in ('ambiguous', 'no_evidence') else 'exact_function'
    parent, args, body, review = stage(case, client, factory, github_auth, monkeypatch)
    job = args['job_id']
    folder = tmp_path / case
    folder.mkdir(mode=0o700)
    write_private(folder, body, review)
    interactive = case_id == 'interactive'
    if interactive:
        from dataclasses import replace
        from evaluation.groq_confirmation import ConfirmationError, Review, dispatch_approved_report
        from test_groq_confirmation import synthetic_review, tty_answer
        from redis import Redis

        assert 'GROQ_API_KEY' not in os.environ and args['simulated'] is True
        pending = Review(job, args['request_sha256'], args['manifest_sha256'],
                         synthetic_review().fingerprint, args['expires_at'])

        def approve(answer, current):
            tty_answer(pending, answer)
            pending.revalidate(current)
            return release_groq(factory, **args)

        for answer, current, reason in [
            ('invalid', pending, 'confirmation_mismatch'),
            ('wrong_job', pending, 'confirmation_job_mismatch'),
            ('exact', replace(pending, fingerprint='0' * 64), 'credential_binding_changed'),
        ]:
            with pytest.raises(ConfirmationError, match=reason):
                approve(answer, current)
        with pytest.raises(ConfirmationError, match='job_not_ready'):
            dispatch_approved_report(factory, job, lambda _: pytest.fail('unauthorized dispatch'))
        with factory() as db:
            assert db.get(InvestigationReportJob, job).status == 'held'
            assert db.scalar(select(InvestigationExecutorApproval)) is None
            assert db.scalar(select(InvestigationReportOutbox)) is None
            assert db.scalar(select(InvestigationUsageReservation)) is None
        with Redis(unix_socket_path=os.environ['REPOPILOT_MANAGED_REDIS_SOCKET'], socket_timeout=2) as broker:
            assert broker.llen('celery') == 0
        approval = approve('exact', pending)
    else:
        approval = release_groq(factory, **args)
    with pytest.raises(ModelError, match='approval_invalid'):
        release_groq(factory, **args)
    calls, deliveries = [], []

    def respond(req):
        calls.append(req.url.path)
        assert str(req.url) == ENDPOINT and req.method == 'POST' and 'Authorization' not in req.headers
        assert req.content == canonical(body) and body['tool_choice'] == 'none' and 'tools' not in body
        assert body['model'] == GROQ_MODEL and body['max_completion_tokens'] == 1024
        assert body['reasoning_effort'] == 'low' and body['include_reasoning'] is False
        assert body['response_format']['json_schema']['strict'] and not body['stream']
        if case_id == 'provider_error':
            return httpx.Response(429, headers={'Retry-After': '1'})
        schema = body['response_format']['json_schema']['schema']
        data = json.loads(body['messages'][1]['content'])
        refs = [{k: e[k] for k in ('chunk_id', 'snapshot_id', 'commit_sha', 'start_line', 'end_line')}
                for e in data['evidence']]
        if case_id == 'invalid_citation':
            refs[0]['end_line'] += 1
        draft = {'summary': 'Controlled Groq fixture response.', 'hypotheses': [{
            'title': 'Inspect the selected area', 'explanation': 'The cause is uncertain.', 'observations': [],
            'missing_or_contradictory': ['Missing runtime context.'], 'evidence': refs,
            'contradictory_evidence': []}] if refs else [], 'missing_evidence': ['Missing runtime context.'],
            'next_steps': ['Review the fixture.'], 'warnings': ['Synthetic response.']}
        if case_id == 'invalid_draft':
            draft['next_steps'] = ['untrusted-text'] * 5
        assert set(draft) == set(schema['required'])
        for hypothesis in draft['hypotheses']:
            assert set(hypothesis) == set(schema['$defs']['HypothesisDraft']['required'])
        return httpx.Response(200, json=response(json.dumps(draft)))

    model = GroqInvestigationModel(transport=httpx.MockTransport(respond))
    # Exercise the worker's own synthetic source selection on successful deliveries.
    def forbid_live_github():
        raise AssertionError('A synthetic report must never construct a live GitHub client')

    monkeypatch.setattr(report_worker, 'get_github_client', forbid_live_github)
    monkeypatch.setattr(report_worker, 'process_report', partial(report_worker.process_report,
                        factory=factory, github=github_auth if case_id == 'revoked' else None, model=model))
    if case_id == 'expired':
        with factory.begin() as db:
            db.get(InvestigationExecutorApproval, approval).expires_at = now() - timedelta(seconds=1)
    if case_id == 'evidence_changed':
        with factory.begin() as db:
            db.get(InvestigationEvidenceManifest, parent).digest = 'f' * 64
    if case_id == 'missing':
        with factory.begin() as db:
            db.delete(db.get(InvestigationExecutorApproval, approval))
    if case_id == 'revoked':
        github_auth.repositories = lambda *args: []
    metrics = []
    original = report_worker.process_report

    def observe(*args, **kwargs):
        with capture_report_metrics() as observation:
            metrics.append(observation)
            return original(*args, **kwargs)

    monkeypatch.setattr(report_worker, 'process_report', observe)
    deliver_twice(factory, job, deliveries, scoped=interactive)
    assert len(metrics) == 2 and metrics[1].transport_ns is None
    if case_id in ('interactive', 'invalid_draft', 'invalid_citation'):
        assert metrics[0].transport_ns > 0
        assert (metrics[0].input_tokens, metrics[0].output_tokens, metrics[0].reasoning_tokens) == (1000, 250, 75)
        assert metrics[0].rejection == ('too_many_items' if case_id == 'invalid_draft' else None)
        assert 'untrusted-text' not in repr(metrics)
    if interactive:
        with factory() as db:
            used = db.scalars(select(InvestigationExecutorApproval)).one()
            assert used.id == approval and used.state == 'consumed' and used.consumed_at is not None
            event = db.scalars(select(InvestigationReportOutbox)).one()
            assert event.job_id == job and event.status == 'processed' and event.attempts == 1
            assert db.scalars(select(InvestigationUsageReservation)).one().job_id == job
        with pytest.raises(ConfirmationError, match='job_not_ready'):
            dispatch_approved_report(factory, job, lambda _: pytest.fail('duplicate dispatch'))
    sent = case_id not in ('expired', 'revoked', 'evidence_changed', 'missing')
    assert deliveries == ['SUCCESS', 'SUCCESS']
    assert calls == (['/openai/v1/chat/completions'] if sent else [])
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        if case_id in ('missing', 'expired'):
            assert (task.attempts, task.status, task.error_code) == (0, 'failed', 'approval_invalid')
        else:
            assert task.attempts == 1
        assert db.get(InvestigationReportOutbox, job).status == 'processed'
        if case_id != 'missing':
            assert db.get(InvestigationExecutorApproval, approval).state == ('consumed' if sent else 'ready')
        usage = db.scalar(select(InvestigationUsageReservation))
        if not sent:
            assert usage is None
        else:
            assert usage.model == GROQ_MODEL and usage.mode == 'simulated' and usage.reserved_microusd == 0
            assert usage.state == ('uncertain' if case_id == 'provider_error' else 'known')
        if case_id != case and not interactive:
            assert task.status in ('failed', 'cancelled') and db.scalar(select(InvestigationRealReport)) is None
            if case_id == 'provider_error':
                assert task.error_code == 'model_billing_unknown'
            if case_id == 'invalid_draft':
                assert task.error_code == 'model_output_invalid'
            if case_id == 'invalid_citation':
                assert task.error_code == 'model_evidence_invalid'
            return
        assert usage.accounted_microusd == 0 and (usage.input_tokens, usage.output_tokens) == (1000, 250)
        assert task.status == 'completed'
        assert db.scalars(select(InvestigationRealReport)).one().report_job_id == job
    envelope = client.get(report_url(parent)).json()
    report = envelope['report']
    assert (report['provider'], report['model'], report['managed_execution_mode']) == ('groq', GROQ_MODEL, 'simulated')
    assert 'No model inference' in report['disclaimer']
    assert bool(report['hypotheses']) == (case != 'no_evidence')
    assert client.get(report_url(parent)).json() == envelope


def test_only_matching_private_review_can_bind_worker_key(client, factory, github_auth, monkeypatch,
                                                         tmp_path, execution_metadata):
    """Offline verification only. No grant registration or transport, even with matching test evidence."""
    _, args, _, review = stage('exact_function', client, factory, github_auth, monkeypatch)
    path = Path(tmp_path) / 'private-review'
    monkeypatch.setenv('REPOPILOT_GROQ_REVIEW', str(path))
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    synthetic = 'gsk_' + 'z' * 32
    with factory() as db:
        job = db.get(InvestigationReportJob, args['job_id'])
        expiry = args['expires_at']
        record = dict(version='groq-free-grant-v1', database=db.bind.url.database,
                      tenant_id=job.tenant_id, user_id=job.user_id, mode='actual',
                      job_id=job.id, manifest_sha256=digest(canonical(review)), expires_at=expiry.isoformat(),
                      free_only=True, paid_fallback=False, max_charge_microusd=0, disclosure_approved=True,
                      calls=1, retries=0, key_sha256=digest(synthetic.encode()), input_upper_bound=4096)
        for proof in ('project', 'input_bound_proof', 'approval', 'free_terms', 'privacy_review'):
            record[proof + '_sha256'] = digest(proof.encode())
        path.write_bytes(canonical(record))
        path.chmod(0o600)
        with pytest.raises(ModelError, match='model_not_enabled'):
            _binding(db, job, review, expiry, False, sending=True)
        monkeypatch.setenv('GROQ_API_KEY', synthetic)
        binding, secret, grant = _binding(db, job, review, expiry, False, sending=True)
        assert secret.get_secret_value() == synthetic and grant == digest(canonical(record))
        assert _binding(db, job, review, expiry, False) == (binding, None, grant)
        path.chmod(0o644)
        with pytest.raises(ModelError, match='approval_invalid'):
            _binding(db, job, review, expiry, False, sending=True)
        path.chmod(0o600)
        for change in (dict(key_sha256='0' * 64), dict(job_id='other'), dict(free_only=False),
                       dict(input_upper_bound=4097), dict(manifest_sha256='0' * 64),
                       dict(max_charge_microusd=1), dict(max_charge_microusd=False), dict(retries=1),
                       dict(calls=2), dict(paid_fallback=True), dict(disclosure_approved=False)):
            path.write_bytes(canonical(record | change))
            with pytest.raises(ModelError, match='approval_invalid'):
                _binding(db, job, review, expiry, False, sending=True)
        assert db.scalar(select(InvestigationExecutorApproval)) is None
        assert db.scalar(select(InvestigationUsageReservation)) is None


@pytest.mark.parametrize(('failure', 'category'), [
    ('json', 'invalid_json'), ('unknown', 'invalid_shape'), ('empty', 'empty_text'),
    ('text', 'invalid_text_length'), ('reference', 'invalid_reference_format'),
    ('many', 'too_many_items'), ('blank', 'empty_text'), ('long_item', 'invalid_text_length'),
])
def test_diagnostic_categories_keep_untrusted_output_private(failure, category):
    from test_report_model import package
    from app.modules.investigation.report_model import MockInvestigationModel, model_request

    request = package()
    draft = json.loads(MockInvestigationModel().generate(model_request(request), timeout_seconds=2).raw_json)
    if failure == 'unknown':
        draft['untrusted'] = 'untrusted'
    if failure == 'empty':
        draft['summary'] = ''
    if failure == 'blank':
        draft['warnings'] = ['  ']
    if failure == 'text':
        draft['summary'] = 'untrusted' * 100
    if failure == 'long_item':
        draft['warnings'] = ['untrusted' * 100]
    if failure == 'reference':
        draft['hypotheses'][0]['evidence'][0]['chunk_id'] = 'untrusted'
    if failure == 'many':
        draft['warnings'] = ['untrusted'] * 5
    raw = 'untrusted{' if failure == 'json' else json.dumps(draft)
    with capture_report_metrics() as metrics:
        result = parse_chat(json.dumps(response(raw)))
        with pytest.raises(ModelError, match='^model_output_invalid$'):
            validate_draft(result, request)
    assert metrics.rejection == category and 'untrusted' not in repr(metrics)
    with capture_report_metrics() as fresh:
        assert fresh.rejection is None and fresh.reasoning_tokens is None


def test_worker_diagnostic_receipt_is_one_use_and_after_cleanup(tmp_path, monkeypatch):
    from uuid import uuid4
    from evaluation.groq_worker import _save_metrics
    from app.modules.investigation.report_diagnostics import note_transport
    from stat import S_IMODE

    job = str(uuid4())
    packet = response('untrusted')
    del packet['usage']['completion_tokens_details']
    with capture_report_metrics() as metrics:
        note_transport(765)
        parse_chat(json.dumps(packet))
    monkeypatch.setenv('GROQ_API_KEY', 'synthetic-placeholder')
    with pytest.raises(ValueError):
        _save_metrics(tmp_path, job, metrics)
    monkeypatch.delenv('GROQ_API_KEY')
    _save_metrics(tmp_path, job, metrics)
    file = tmp_path / 'worker-metrics.json'
    assert S_IMODE(file.stat().st_mode) == 0o600
    assert json.loads(file.read_bytes()) == dict(job_id=job, transport_ns=765, input_tokens=1000,
        output_tokens=250, reasoning_tokens=None, validation_category=None)
    with pytest.raises(FileExistsError):
        _save_metrics(tmp_path, job, metrics)

"""Controlled external-provider contract on the three frozen synthetic issue contexts."""
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.domain.models import CodeChunk, CodeSnapshot, IndexedFile, InvestigationJob, InvestigationRealReport, Repository, now
from app.evaluation.experiment_executor import (SYNTHETIC_OUTPUT_LIMIT, SYNTHETIC_REPORT_REPOSITORY,
    create_fake_approval, execute_fake, synthetic_report_disclosure)
from app.modules.github.issue_context import build_context
from app.modules.investigation.controlled_report import CASES
from app.modules.investigation.report_model import ModelError, build_package, model_request
from app.modules.investigation.reporting import evidence_inputs
from app.modules.investigation.retrieval import Candidate, fingerprint_chunk
from app.workers.tasks import process_investigation
from test_auth_enrollment import csrf, github_auth as github_auth, sign_in
from test_investigation_evidence import submit
from test_investigation_reports import report_url, request_report
from test_real_report_foundation import add_experiment, response

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / 'apps/api/evaluation/fixtures/local-report-v1'


def setup_case(case_id, client, factory, github, monkeypatch):
    fixture = json.loads((FIXTURES / 'manifest.json').read_bytes())
    title, body = CASES[case_id]
    name, commit = SYNTHETIC_REPORT_REPOSITORY, fixture['commit_identity']
    issue = {'id': 990, 'number': 5, 'title': title, 'body': body, 'state': 'open', 'labels': [], 'comments': 0,
             'created_at': '2026-01-01T00:00:00Z', 'updated_at': '2026-01-01T00:00:00Z'}
    github.repositories = lambda *args: [{'id': 902, 'full_name': name, 'private': False}]
    github.issue = lambda *args: dict(issue)
    github.issue_comments = lambda *args: []
    sign_in(client)
    for route in ('/v1/installations/901/enroll', '/v1/installations/901/repositories/902/select'):
        assert client.post(route, headers=csrf(client)).status_code == 200
    candidates = []
    with factory.begin() as db:
        tenant = db.get(Repository, 902).tenant_id
        snapshot = CodeSnapshot(id=str(uuid4()), tenant_id=tenant, repository_id=902, commit_sha=commit, published=True)
        db.add(snapshot)
        db.flush()
        for entry in fixture['files']:
            if entry['path'] not in fixture['cases'][case_id]['paths']:
                continue
            source = (FIXTURES / entry['path']).read_bytes()
            file = IndexedFile(id=str(uuid4()), snapshot_id=snapshot.id, repository_id=902, tenant_id=tenant,
                               path=entry['path'], content_hash=sha256(source).hexdigest())
            db.add(file)
            db.flush()
            chunk = CodeChunk(id=str(uuid4()), file_id=file.id, repository_id=902, tenant_id=tenant,
                symbol=entry['symbol'], start_line=entry['start_line'], end_line=entry['end_line'], source_text=source.decode())
            db.add(chunk)
            candidates.append((chunk, file))
    def retrieve(_factory, *, queries, **kwargs):
        q = queries[0]
        return [Candidate(c.id, f.id, f.path, c.symbol, c.start_line, c.end_line, fingerprint_chunk(c, f),
                          q.id, sha256(q.text.encode()).hexdigest(), rank, 0)
                for rank, (c, f) in enumerate(candidates, 1)]
    monkeypatch.setattr('app.modules.investigation.retrieval.retrieve_candidates', retrieve)
    parent = submit(client)
    process_investigation(parent, factory, github)
    job = request_report(client, parent)
    experiment = add_experiment(factory, job, output_limit=SYNTHETIC_OUTPUT_LIMIT)
    with factory() as db:
        rows = evidence_inputs(db, db.get(InvestigationJob, parent), db.get(CodeSnapshot, snapshot.id))
    request = model_request(build_package(investigation_id=parent, repository_id=902, issue_id=990, issue_number=5,
        context=build_context(issue, [], 902, name, 5, get_settings()), repository_name=name,
        commit_sha=commit, snapshot_id=snapshot.id, evidence=rows))
    return parent, job, experiment, request


@pytest.mark.parametrize('case_id', list(CASES))
def test_managed_fixture(case_id, client, factory, github_auth, monkeypatch):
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
    approval = create_fake_approval(factory, **ids, manifest=manifest, expires_at=now() + timedelta(minutes=5))
    calls = []
    def respond(req):
        assert json.loads(req.content) == payload and sha256(req.content).hexdigest() == manifest['request_sha256']
        calls.append(req.url.path)
        refs = [{k: getattr(e, k) for k in ('chunk_id', 'snapshot_id', 'commit_sha', 'start_line', 'end_line')}
                for e in request.untrusted_data.evidence]
        draft = {'summary': 'Controlled managed fixture response.', 'hypotheses': [{
            'title': 'Inspect the selected area', 'explanation': 'The cause is uncertain.', 'observations': [],
            'missing_or_contradictory': ['Runtime context is missing.'], 'evidence': refs,
            'contradictory_evidence': []}] if refs else [], 'missing_evidence': ['Runtime context is missing.'],
            'next_steps': ['Review the fixture.'], 'warnings': ['Synthetic response.']}
        return response(json.dumps(draft))
    def execute():
        execute_fake(factory, root=ROOT, **ids, approval_id=approval, manifest=manifest,
                     transport=httpx.MockTransport(respond), github=github_auth)
    execute()
    with pytest.raises(ModelError, match='approval_invalid'):
        execute()
    assert calls == ['/v1/responses']
    with factory() as db:
        assert len(db.scalars(select(InvestigationRealReport).where(InvestigationRealReport.report_job_id == job)).all()) == 1
    envelope = client.get(report_url(parent)).json()
    assert envelope['status'] == 'completed' and envelope['report']['managed_execution_mode'] == 'simulated'
    assert bool(envelope['report']['hypotheses']) == (case_id != 'no_evidence')
    assert client.get(report_url(parent)).json() == envelope

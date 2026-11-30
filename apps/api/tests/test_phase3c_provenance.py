"""Evidence-v2 provenance is explicit and cannot weaken legacy evidence."""
from copy import deepcopy
from hashlib import sha256
import json
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.domain.models import (CodeSnapshot, InvestigationEvidence, InvestigationEvidenceManifest,
                               InvestigationJob, SnapshotPublication, now)
from app.modules.auth.session import utc
from app.modules.investigation.report_model import ModelError
from app.modules.investigation.reporting import evidence_inputs
from app.modules.investigation.retrieval import InvalidEvidence, evidence_manifest_digest, load_verified_evidence
from app.modules.investigation.retrieval_provenance import validated_provenance
from app.workers.tasks import process_investigation
from test_auth_enrollment import csrf, github_auth, sign_in  # noqa: F401
from test_investigation_evidence import context, stub_retrieval, submit


def provenance():
    return {'version': 'retrieval-provenance-v1', 'algorithm': 'p3c-lex-sem-rrf-v1',
        'contributors': [{'method': 'keyword', 'query_id': 'title_terms', 'rank': 2},
                         {'method': 'semantic', 'query_id': 'semantic', 'rank': 1}],
        'embedding': {'provider': 'fixture', 'model': 'fixture/model', 'version': 'v1',
            'revision': 'revision-1', 'dimensions': 3, 'normalization': 'l2',
            'representation_contract': 'a' * 64}}


def test_v2_accepts_existing_local_onnx_version_contract():
    value = provenance()
    value['embedding']['provider'] = 'local-onnx'
    value['embedding']['version'] = 'a' * 40 + ':' + 'b' * 24
    assert validated_provenance(value, method='fused', algorithm=value['algorithm'])['embedding']['version'] == (
        'a' * 40 + ':' + 'b' * 24)


@pytest.fixture
def completed(client, factory, github_auth, monkeypatch):  # noqa: F811
    _, chunk_id = context(client, factory, github_auth)
    stub_retrieval(monkeypatch, factory, chunk_id)
    job_id = submit(client)
    process_investigation(job_id, factory, github_auth)
    return job_id


def test_v1_digest_remains_byte_for_byte_compatible(factory, completed):
    with factory() as db:
        job = db.get(InvestigationJob, completed)
        snapshot = db.get(CodeSnapshot, job.snapshot_id)
        rows = load_verified_evidence(db, job, snapshot)
        doc = {'version': 'evidence-v1', 'job_id': job.id, 'snapshot_id': job.snapshot_id,
            'repository_id': job.repository_id, 'tenant_id': job.tenant_id,
            'commit_sha': job.snapshot_commit_sha, 'items': [
                [item.id, item.chunk_id, item.rank, item.query_id, item.query_hash,
                 item.query_rank, item.method, item.chunk_fingerprint,
                 utc(item.created_at).isoformat(timespec='microseconds')] for item, _, _ in rows]}
        expected = sha256(json.dumps(doc, ensure_ascii=True, sort_keys=True,
                                    separators=(',', ':')).encode('ascii')).hexdigest()
        assert job.evidence_manifest_version == 'evidence-v1'
        assert evidence_manifest_digest(job, rows) == expected
        assert db.get(InvestigationEvidenceManifest, job.id).digest == expected


def test_v1_canonical_digest_matches_fixed_golden_value():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    job = SimpleNamespace(id='job-1', snapshot_id='snap-1', repository_id=7, tenant_id=8,
                          snapshot_commit_sha='a' * 40)
    item = SimpleNamespace(id='item-1', chunk_id='chunk-1', rank=1, query_id='title_terms',
        query_hash='b' * 64, query_rank=2, method='keyword', chunk_fingerprint='c' * 64,
        created_at=datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
    assert evidence_manifest_digest(job, [(item, None, None)]) == (
        'dec540ea4c9305dd2fa3c584d98f49d2ee6e8c14706d15515edb6ea5b950677c')


def install_test_v2(factory, job_id):
    """Create a separate synthetic v2 job; the version is fixed at INSERT."""
    with factory.begin() as db:
        original = db.get(InvestigationJob, job_id)
        old_item = db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.job_id == job_id))
        snapshot = db.get(CodeSnapshot, original.snapshot_id)
        if not db.get(SnapshotPublication, snapshot.id):
            db.add(SnapshotPublication(snapshot_id=snapshot.id, repository_id=original.repository_id,
                tenant_id=original.tenant_id, commit_sha=original.snapshot_commit_sha,
                file_count=snapshot.file_count, chunk_count=snapshot.chunk_count,
                skipped_count=snapshot.skipped_count))
            db.flush()
        fields = {column.name: getattr(original, column.name) for column in InvestigationJob.__table__.columns}
        fields.update(id=str(uuid4()), status='running', completed_at=None, created_at=now(), updated_at=now(),
                      evidence_manifest_version='evidence-v2', query_version='p3c-lex-sem-rrf-v1')
        job = InvestigationJob(**fields)
        db.add(job)
        db.flush()
        item = InvestigationEvidence(id=str(uuid4()), job_id=job.id, snapshot_id=job.snapshot_id,
            repository_id=job.repository_id, tenant_id=job.tenant_id, chunk_id=old_item.chunk_id,
            rank=1, query_id='hybrid', query_hash='a' * 64, query_rank=1,
            chunk_fingerprint=old_item.chunk_fingerprint, method='fused', retrieval_provenance=provenance())
        db.add(item)
        db.flush()
        rows = load_verified_evidence(db, job, snapshot)
        digest = evidence_manifest_digest(job, rows, version='evidence-v2')
        recorded = now()
        db.add(InvestigationEvidenceManifest(job_id=job.id, snapshot_id=job.snapshot_id,
            repository_id=job.repository_id, tenant_id=job.tenant_id, commit_sha=job.snapshot_commit_sha,
            evidence_count=len(rows), digest=digest, version='evidence-v2', recorded_at=recorded))
        job.status = 'completed'
        job.completed_at = now()
        return job.id


def test_v2_is_readable_with_explicit_provenance_and_authorization(client, factory, github_auth, completed):  # noqa: F811
    completed = install_test_v2(factory, completed)
    url = f'/v1/repositories/902/investigations/{completed}/evidence'
    result = client.get(url)
    assert result.status_code == 200
    item = result.json()['items'][0]
    assert item['method'] == 'fused' and item['retrieval_provenance'] == provenance()
    github_auth.include_repository = False
    assert client.get(url).status_code == 404


def test_v2_report_evidence_rechecks_the_manifest(factory, completed):
    completed = install_test_v2(factory, completed)
    with factory() as db:
        job = db.get(InvestigationJob, completed)
        assert len(evidence_inputs(db, job, db.get(CodeSnapshot, job.snapshot_id))) == 1
    with factory.begin() as db:
        item = db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.job_id == completed))
        changed = deepcopy(item.retrieval_provenance)
        changed['contributors'][0]['rank'] = 9
        item.retrieval_provenance = changed
    with factory() as db:
        job = db.get(InvestigationJob, completed)
        with pytest.raises(ModelError, match='evidence_unavailable'):
            evidence_inputs(db, job, db.get(CodeSnapshot, job.snapshot_id))


def test_v2_cross_tenant_read_is_denied(client, factory, github_auth, completed):  # noqa: F811
    completed = install_test_v2(factory, completed)
    url = f'/v1/repositories/902/investigations/{completed}/evidence'
    assert client.post('/v1/auth/logout', headers=csrf(client)).status_code == 200
    github_auth.user_id = github_auth.account_id = 78
    sign_in(client)
    assert client.get(url).status_code == 404


@pytest.mark.parametrize('tamper', ['missing_manifest', 'missing_publication', 'revoked_publication', 'wrong_version', 'rank',
                                     'algorithm', 'stripped', 'model'])
def test_v2_tampering_fails_closed(client, factory, completed, tamper):
    completed = install_test_v2(factory, completed)
    with factory.begin() as db:
        job = db.get(InvestigationJob, completed)
        manifest = db.get(InvestigationEvidenceManifest, completed)
        item = db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.job_id == completed))
        if tamper == 'missing_manifest':
            db.delete(manifest)
        elif tamper == 'missing_publication':
            db.delete(db.get(SnapshotPublication, job.snapshot_id))
        elif tamper == 'revoked_publication':
            publication = db.get(SnapshotPublication, job.snapshot_id)
            publication.revoked_at, publication.revocation_reason = now(), 'integrity'
        elif tamper == 'wrong_version':
            manifest.version = 'evidence-v1'
        elif tamper == 'rank':
            data = deepcopy(item.retrieval_provenance)
            data['contributors'][0]['rank'] += 1
            item.retrieval_provenance = data
        elif tamper == 'algorithm':
            job.query_version = 'other-v1'
        elif tamper == 'stripped':
            item.method = 'keyword'
            item.retrieval_provenance = None
        else:
            data = deepcopy(item.retrieval_provenance)
            data['embedding']['model'] = 'different'
            item.retrieval_provenance = data
    with factory() as db:
        job = db.get(InvestigationJob, completed)
        with pytest.raises(InvalidEvidence):
            load_verified_evidence(db, job, db.get(CodeSnapshot, job.snapshot_id))
    assert client.get(f'/v1/repositories/902/investigations/{completed}/evidence').status_code == 409
    status = client.get(f'/v1/repositories/902/investigations/{completed}')
    assert status.status_code == 200 and status.json()['retrieval_status'] == 'snapshot_unavailable'
    assert client.get(f'/v1/repositories/902/investigations/{completed}/report').status_code == 409


def test_database_prevents_complete_v2_downgrade(client, factory, completed):
    completed = install_test_v2(factory, completed)
    with pytest.raises(IntegrityError), factory.begin() as db:
        job = db.get(InvestigationJob, completed)
        item = db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.job_id == completed))
        db.delete(db.get(InvestigationEvidenceManifest, completed))
        item.method = 'keyword'
        item.retrieval_provenance = None
        job.query_version = 'terms-v2'
        job.evidence_manifest_version = 'evidence-v1'
        db.flush()
    with factory() as db:
        job = db.get(InvestigationJob, completed)
        assert job.evidence_manifest_version == 'evidence-v2'
        assert db.get(InvestigationEvidenceManifest, completed).version == 'evidence-v2'
    assert client.get(f'/v1/repositories/902/investigations/{completed}/evidence').status_code == 200


def test_legacy_version_rejects_hybrid_provenance_even_with_old_manifest(client, factory, completed):
    with factory.begin() as db:
        item = db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.job_id == completed))
        item.method = 'fused'
        item.retrieval_provenance = provenance()
    assert client.get(f'/v1/repositories/902/investigations/{completed}/evidence').status_code == 409


@pytest.mark.parametrize('method', ['keyword', 'symbol', 'semantic', 'fused'])
def test_method_claim_must_match_contributors(method):
    value = provenance()
    if method == 'fused':
        assert validated_provenance(value, method=method, algorithm='p3c-lex-sem-rrf-v1')['embedding']['dimensions'] == 3
    else:
        with pytest.raises(ValueError, match='invalid_retrieval_provenance'):
            validated_provenance(value, method=method, algorithm='p3c-lex-sem-rrf-v1')


@pytest.mark.parametrize(('method', 'algorithm'), [
    ('symbol', 'symbol-only-v1'), ('semantic', 'p3c-semantic-v1'),
])
def test_each_single_method_preserves_explicit_rank_and_model_identity(method, algorithm):
    value = provenance()
    value['algorithm'] = algorithm
    value['contributors'] = [{'method': method, 'query_id': 'source', 'rank': 3}]
    if method != 'semantic':
        value['embedding'] = None
    result = validated_provenance(value, method=method, algorithm=algorithm)
    assert result['contributors'][0]['rank'] == 3
    assert (result['embedding'] is not None) == (method == 'semantic')


def test_fused_item_can_have_one_source_and_still_bind_semantic_configuration():
    value = provenance()
    value['contributors'] = [value['contributors'][0]]
    result = validated_provenance(value, method='fused', algorithm='p3c-lex-sem-rrf-v1')
    assert len(result['contributors']) == 1
    assert result['embedding']['model'] == 'fixture/model'


@pytest.mark.parametrize('change', ['missing_model', 'extra_field', 'duplicate', 'invalid_rank', 'invalid_digest'])
def test_invalid_provenance_fails_closed(change):
    value = provenance()
    if change == 'missing_model':
        value['embedding'] = None
    elif change == 'extra_field':
        value['source_text'] = 'untrusted text'
    elif change == 'duplicate':
        value['contributors'].append(deepcopy(value['contributors'][0]))
    elif change == 'invalid_rank':
        value['contributors'][0]['rank'] = 0
    else:
        value['embedding']['representation_contract'] = 'not-a-digest'
    with pytest.raises(ValueError, match='invalid_retrieval_provenance'):
        validated_provenance(value, method='fused', algorithm='p3c-lex-sem-rrf-v1')


@pytest.mark.parametrize('algorithm', ['unknown-v1', 'terms-v2', '', None])
def test_unknown_v2_algorithm_is_rejected_even_when_record_claim_matches(algorithm):
    value = provenance()
    value['algorithm'] = algorithm
    with pytest.raises(ValueError, match='invalid_retrieval_provenance'):
        validated_provenance(value, method='fused', algorithm=algorithm)


def test_semantic_algorithm_rejects_incompatible_contributor_claims():
    value = provenance()
    value['contributors'] = [{'method': 'symbol', 'query_id': 'symbol', 'rank': 1}]
    with pytest.raises(ValueError, match='invalid_retrieval_provenance'):
        validated_provenance(value, method='fused', algorithm='p3c-lex-sem-rrf-v1')


@pytest.mark.parametrize('algorithm', ['p3c-semantic-v1', 'p3c-lex-sem-rrf-v1',
                                      'p3c-lex-sym-sem-rrf-v1', 'lexical-symbol-rrf-v1',
                                      'lexical-symbol-context-rrf-v1', 'unknown-v1'])
def test_empty_v2_semantic_or_fused_result_fails_even_with_matching_manifest(client, factory, completed, algorithm):
    completed = install_test_v2(factory, completed)
    with factory.begin() as db:
        job = db.get(InvestigationJob, completed)
        manifest = db.get(InvestigationEvidenceManifest, completed)
        db.delete(db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.job_id == completed)))
        job.query_version = algorithm
        # Construct a syntactically consistent digest directly to prove the
        # reader rejects missing job-level metadata, not merely a stale hash.
        doc = {'version': 'evidence-v2', 'job_id': job.id, 'snapshot_id': job.snapshot_id,
            'repository_id': job.repository_id, 'tenant_id': job.tenant_id,
            'commit_sha': job.snapshot_commit_sha, 'items': [], 'query_version': algorithm,
            'retrieval_provenance': []}
        manifest.evidence_count = 0
        manifest.digest = sha256(json.dumps(doc, ensure_ascii=True, sort_keys=True,
                                           separators=(',', ':')).encode('ascii')).hexdigest()
    with factory() as db:
        job = db.get(InvestigationJob, completed)
        with pytest.raises(InvalidEvidence, match='invalid_manifest_algorithm|missing_v2_result_provenance'):
            load_verified_evidence(db, job, db.get(CodeSnapshot, job.snapshot_id))
        with pytest.raises(InvalidEvidence):
            evidence_manifest_digest(job, [], version='evidence-v2')
    response = client.get(f'/v1/repositories/902/investigations/{completed}')
    assert response.status_code == 200 and response.json()['retrieval_status'] == 'snapshot_unavailable'


def test_empty_symbol_only_result_preserves_a_bound_version(factory, completed):
    completed = install_test_v2(factory, completed)
    with factory.begin() as db:
        job = db.get(InvestigationJob, completed)
        manifest = db.get(InvestigationEvidenceManifest, completed)
        db.delete(db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.job_id == completed)))
        job.query_version = 'symbol-only-v1'
        manifest.evidence_count = 0
        manifest.digest = evidence_manifest_digest(job, [], version='evidence-v2')
    with factory() as db:
        job = db.get(InvestigationJob, completed)
        assert load_verified_evidence(db, job, db.get(CodeSnapshot, job.snapshot_id)) == []

"""Evidence-v2 mechanics from real retrieval of developer-authored fixture vectors.

This test-only mapping deliberately does not enable an application evidence writer,
prove that a model ran, or measure retrieval quality.
"""
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.domain.models import (AuthSession, CodeSnapshot, InvestigationEvidence,
                               InvestigationEvidenceManifest, InvestigationJob, now)
from app.evaluation.phase3c_semantic import build_variant, retrieve_semantic
from app.evaluation.phase3d_comparison import compare
from app.modules.ingestion.citations import github_citation
from app.modules.investigation.query_builder import build_queries_for_version
from app.modules.investigation.retrieval import (InvalidEvidence, load_verified_evidence,
                                                  readable_snapshot, record_evidence_manifest,
                                                  retrieve_candidates)
from test_phase3c_semantic_pg import arguments, pg_fixture  # noqa: F401


def test_five_way_comparison_uses_scoped_fixture_vectors(pg_fixture):  # noqa: F811
    """Exercise the adapter against PostgreSQL, without claiming model quality."""
    factory, fixture = pg_fixture
    example = fixture.examples[0]
    values = arguments(fixture)
    semantic = retrieve_semantic(factory, **values)
    cases = [{'id': 'controlled-case', 'title': example.issue.title,
              'body': example.issue.body or ''}]
    results = compare(factory, cases, scope=semantic.scope, identity=values['identity'],
                      query_vectors={'controlled-case': values['query_vector']},
                      repetitions=1, allow_synthetic=True)
    assert len(results) == 5
    assert {row['variant'] for row in results} == {
        'terms-v2', 'lexical-symbol-rrf-v1', 'p3c-semantic-v1',
        'p3c-lex-sem-rrf-v1', 'p3c-lex-sym-sem-rrf-v1'}
    assert all(row['id'] == 'controlled-case' for row in results)


def test_fused_results_survive_v2_persistence_and_detect_tampering(pg_fixture):  # noqa: F811
    factory, fixture = pg_fixture
    example = fixture.examples[0]
    queries = build_queries_for_version('terms-v2', example.issue.title, example.issue.body or '',
                                        example.issue.labels, 3)
    lexical = retrieve_candidates(factory, queries=queries, snapshot_id=fixture.snapshot_id,
        repository_id=fixture.repository_id, tenant_id=fixture.tenant_id, commit=fixture.commit,
        full_name=fixture.repository, per_query_limit=10, evidence_limit=20,
        ranking_context=(example.issue.title, example.issue.body or ''))
    semantic = retrieve_semantic(factory, **arguments(fixture))
    variant = build_variant(factory, 'p3c-lex-sem-rrf-v1', scope=semantic.scope,
                            semantic=semantic, lexical=lexical)
    assert variant.results and any('semantic' in dict(item.source_ranks) for item in variant.results)
    lexical_by_id = {item.chunk_id: item for item in lexical}
    identity = variant.identity
    embedding = {'provider': identity.provider, 'model': identity.model, 'version': identity.version,
                 'revision': identity.revision, 'dimensions': identity.dimensions,
                 'normalization': identity.normalization, 'representation_contract': identity.contract}
    job_id, session_id = str(uuid4()), 'a' * 64
    with factory.begin() as db:
        db.add(AuthSession(id_hash=session_id, user_id=fixture.user_id, tenant_id=fixture.tenant_id,
            github_token_ciphertext='synthetic', csrf_hash='b' * 64, expires_at=now() + timedelta(hours=1)))
        db.flush()
        job = InvestigationJob(id=job_id, repository_id=fixture.repository_id, tenant_id=fixture.tenant_id,
            user_id=fixture.user_id, session_hash=session_id, issue_id=example.issue.issue_id,
            issue_number=example.issue.number, operation='code_evidence', snapshot_id=fixture.snapshot_id,
            snapshot_commit_sha=fixture.commit, source_repository_name=fixture.repository,
            query_version=variant.version, evidence_manifest_version='evidence-v2', query_limit=3,
            per_query_limit=10, evidence_limit=20, query_body_limit=4000, issue_updated_at=now(),
            context_retrieved_at=now(), status='running')
        db.add(job)
        db.flush()
        for rank, result in enumerate(variant.results, 1):
            candidate = result.candidate
            contributors = [{'method': 'keyword' if method == 'lexical' else method,
                'query_id': lexical_by_id[candidate.chunk_id].query_id if method == 'lexical'
                            else 'phase3c_semantic', 'rank': source_rank}
                for method, source_rank in result.source_ranks]
            provenance = {'version': 'retrieval-provenance-v1', 'algorithm': variant.version,
                          'contributors': contributors, 'embedding': embedding}
            db.add(InvestigationEvidence(id=str(uuid4()), job_id=job.id, snapshot_id=fixture.snapshot_id,
                repository_id=fixture.repository_id, tenant_id=fixture.tenant_id,
                chunk_id=candidate.chunk_id, rank=rank, query_id=candidate.query_id,
                query_hash=candidate.query_hash, query_rank=candidate.query_rank,
                chunk_fingerprint=candidate.chunk_fingerprint, method='fused', retrieval_provenance=provenance))
        db.flush()
        snapshot = db.get(CodeSnapshot, fixture.snapshot_id)
        record_evidence_manifest(db, job, snapshot)
        job.status, job.completed_at = 'completed', now()

    with factory() as db:
        job = db.get(InvestigationJob, job_id)
        snapshot = readable_snapshot(db, job, allow_historical=True)
        rows = load_verified_evidence(db, job, snapshot)
        manifest = db.get(InvestigationEvidenceManifest, job_id)
        assert manifest.version == 'evidence-v2' and manifest.evidence_count == len(variant.results)
        for rank, ((item, chunk, file), result) in enumerate(zip(rows, variant.results, strict=True), 1):
            assert (item.rank, item.chunk_id, item.chunk_fingerprint) == (
                rank, result.candidate.chunk_id, result.candidate.chunk_fingerprint)
            assert item.retrieval_provenance['embedding'] == embedding
            assert [(entry['method'], entry['rank']) for entry in item.retrieval_provenance['contributors']] == [
                ('keyword' if method == 'lexical' else method, source_rank)
                for method, source_rank in result.source_ranks]
            assert github_citation(fixture.repository, job.snapshot_commit_sha, file.path,
                                   chunk.start_line, chunk.end_line).endswith(
                                       f'{file.path}#L{chunk.start_line}-L{chunk.end_line}')

    # Superseding this test-only snapshot preserves its valid publication record.
    with factory.begin() as db:
        db.get(CodeSnapshot, fixture.snapshot_id).published = False
    with factory() as db:
        job = db.get(InvestigationJob, job_id)
        snapshot = readable_snapshot(db, job, allow_historical=True)
        assert len(load_verified_evidence(db, job, snapshot)) == len(variant.results)

    # Distinct fixture mutation: a changed recorded candidate rank must fail
    # verification against the original manifest.
    with factory.begin() as db:
        item = db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.job_id == job_id)
                         .order_by(InvestigationEvidence.rank))
        changed = deepcopy(item.retrieval_provenance)
        changed['contributors'][0]['rank'] += 1
        item.retrieval_provenance = changed
    with factory() as db:
        job = db.get(InvestigationJob, job_id)
        with pytest.raises(InvalidEvidence, match='invalid_manifest'):
            load_verified_evidence(db, job, db.get(CodeSnapshot, fixture.snapshot_id))

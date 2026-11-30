"""Optional real PostgreSQL mechanics using only fixed developer-authored vectors."""
import os
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.domain.models import ChunkEmbedding, CodeChunk, CodeSnapshot, IndexedFile, Repository, SnapshotPublication, now
from app.evaluation import capture_synthetic as capture
from app.evaluation.phase3c_semantic import ModelIdentity, build_variant, fuse_rankings, retrieve_semantic
from app.modules.ingestion.embeddings import EmbeddingError
from app.modules.investigation.retrieval import Candidate, SnapshotUnavailable, fingerprint_chunk
from test_phase3a_capture_pg import _target_and_output


@pytest.fixture
def pg_fixture(request):
    if os.environ.get('RP_PHASE3C_PG') != '1':
        pytest.skip('requires an explicitly marked disposable PostgreSQL database')
    # This guard is evaluated before the destructive factory is requested.
    _target_and_output()
    factory = request.getfixturevalue('factory')
    fixture = capture.load_registered_fixture(capture.FIXTURE_PATH)
    capture.seed_synthetic_fixture(factory, fixture)
    return factory, fixture


def arguments(fixture):
    provider = capture.ControlledProvider()
    identity = ModelIdentity(provider.provider, provider.model, provider.version, provider.revision,
                             provider.dimensions, provider.contract, provider.normalization)
    return {'identity': identity, 'query_vector': [1., 0., 0.], 'snapshot_id': fixture.snapshot_id,
            'repository_id': fixture.repository_id, 'tenant_id': fixture.tenant_id,
            'commit': fixture.commit, 'full_name': fixture.repository, 'allow_synthetic': True}


def test_controlled_vectors_use_real_postgresql_and_preserve_order(pg_fixture):
    factory, fixture = pg_fixture
    result = retrieve_semantic(factory, **arguments(fixture))
    assert result.eligible_chunks == 6 and len(result.candidates) == 6
    assert result.candidates[0].chunk_id == fixture.chunks[0].id
    assert result == retrieve_semantic(factory, **arguments(fixture))
    assert all(len(item.chunk_fingerprint) == 64 for item in result.candidates)


def test_missing_vectors_and_stale_source_are_rejected(pg_fixture):
    factory, fixture = pg_fixture
    with factory.begin() as db:
        db.execute(delete(ChunkEmbedding).where(ChunkEmbedding.chunk_id == fixture.chunks[0].id))
    with pytest.raises(EmbeddingError, match='embeddings_incomplete'):
        retrieve_semantic(factory, **arguments(fixture))


def test_changed_source_fingerprint_is_rejected(pg_fixture):
    factory, fixture = pg_fixture
    with factory.begin() as db:
        db.get(CodeChunk, fixture.chunks[0].id).source_text = 'changed source\n'
    with pytest.raises(EmbeddingError, match='embedding_integrity_failed'):
        retrieve_semantic(factory, **arguments(fixture))


def test_wrong_model_contract_is_not_reused(pg_fixture):
    factory, fixture = pg_fixture
    values = arguments(fixture)
    original = values['identity']
    values['identity'] = ModelIdentity(original.provider, original.model, original.version,
        'other-revision', original.dimensions, original.contract, original.normalization)
    with pytest.raises(EmbeddingError, match='embeddings_incomplete'):
        retrieve_semantic(factory, **values)


@pytest.mark.parametrize('change', ['disabled_repository', 'revoked_publication'])
def test_revoked_access_cannot_fetch_vectors(pg_fixture, change):
    factory, fixture = pg_fixture
    with factory.begin() as db:
        if change == 'disabled_repository':
            db.get(Repository, fixture.repository_id).enabled = False
        else:
            publication = db.get(SnapshotPublication, fixture.snapshot_id)
            publication.revoked_at = now()
            publication.revocation_reason = 'security'
    with pytest.raises(SnapshotUnavailable):
        retrieve_semantic(factory, **arguments(fixture))


@pytest.mark.parametrize('change', ['tenant', 'commit', 'repository_name'])
def test_wrong_source_identity_is_rejected(pg_fixture, change):
    factory, fixture = pg_fixture
    values = arguments(fixture)
    if change == 'tenant':
        values['tenant_id'] += 1
    elif change == 'commit':
        values['commit'] = 'b' * 40
    else:
        values['full_name'] = 'forged/repository'
    with pytest.raises(SnapshotUnavailable):
        retrieve_semantic(factory, **values)


def test_fusion_enforces_snapshot_scope_and_source_fingerprints(pg_fixture):
    factory, fixture = pg_fixture
    semantic = retrieve_semantic(factory, **arguments(fixture))
    original = semantic.candidates[0]
    result = build_variant(factory, 'p3c-lex-sem-rrf-v1', scope=semantic.scope,
                           semantic=semantic, lexical=[original])
    assert result.scope == semantic.scope
    assert ('lexical', 1) in result.results[0].source_ranks
    assert ('semantic', 1) in result.results[0].source_ranks
    with pytest.raises(ValueError, match='candidate_integrity_failed'):
        fuse_rankings(factory, {'lexical': [replace(original, path='forged.py')]}, scope=semantic.scope)

    # Same tenant/repository, different pinned snapshot: valid metadata must still
    # not be mixed into the original result. Nothing is executed from the source.
    snap_id, file_id, chunk_id = (str(uuid4()) for _ in range(3))
    with factory.begin() as db:
        db.add(CodeSnapshot(id=snap_id, repository_id=fixture.repository_id, tenant_id=fixture.tenant_id,
                            commit_sha='b' * 40, published=False))
        db.flush()
        file = IndexedFile(id=file_id, snapshot_id=snap_id, repository_id=fixture.repository_id,
                           tenant_id=fixture.tenant_id, path='src/other.py', content_hash='a' * 64)
        db.add(file)
        db.flush()
        chunk = CodeChunk(id=chunk_id, file_id=file_id, repository_id=fixture.repository_id,
                          tenant_id=fixture.tenant_id, symbol='other', start_line=1, end_line=1,
                          source_text='def other(): pass\n')
        db.add(chunk)
        db.flush()
        foreign = Candidate(chunk.id, file.id, file.path, chunk.symbol, 1, 1,
                            fingerprint_chunk(chunk, file), 'keyword', 'a' * 64, 1, 0)
    with pytest.raises(ValueError, match='foreign_or_missing_candidate'):
        build_variant(factory, 'p3c-lex-sem-rrf-v1', scope=semantic.scope,
                      semantic=semantic, lexical=[foreign])

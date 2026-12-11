"""Mechanics only: no model or independently labeled relevance evidence."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.evaluation import phase3c_semantic as experiment
from app.modules.ingestion.embeddings import EmbeddingError
from app.modules.investigation.retrieval import Candidate, SnapshotUnavailable


def model(**changes):
    return experiment.ModelIdentity(**({'provider': 'fake', 'model': 'controlled', 'version': '1',
        'revision': 'fixture-1', 'dimensions': 2, 'contract': 'a' * 64, 'normalization': 'none'} | changes))


def candidate(key, path='src/example.py', start=1):
    return Candidate(key, 'file-' + key, path, 'symbol', start, start, 'f' * 64,
                     'test', 'a' * 64, 1, 0)


def scope():
    return experiment.SourceScope('snapshot', 1, 2, 'a' * 40, 'fixture/repo')


@pytest.mark.parametrize('changes', [
    {'provider': 'openai'}, {'dimensions': True}, {'dimensions': 0}, {'dimensions': 2001},
    {'contract': 'not-a-digest'}, {'normalization': 'unknown'}, {'version': ''}, {'revision': ''},
])
def test_model_identity_is_bounded_and_provider_allowlisted(changes):
    with pytest.raises(ValueError, match='invalid_model_identity'):
        model(**changes)


def test_fake_vectors_require_explicit_test_opt_in(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'production')
    with pytest.raises(EmbeddingError, match='synthetic_not_enabled'):
        experiment.retrieve_semantic(None, identity=model(), query_vector=[1., 0.], snapshot_id='snapshot',
            repository_id=1, tenant_id=1, commit='a' * 40, full_name='fixture/repo', allow_synthetic=True)
    monkeypatch.setenv('APP_ENV', 'test')
    with pytest.raises(EmbeddingError, match='synthetic_not_enabled'):
        experiment.retrieve_semantic(None, identity=model(), query_vector=[1., 0.], snapshot_id='snapshot',
            repository_id=1, tenant_id=1, commit='a' * 40, full_name='fixture/repo')


def test_invalid_vector_rejected_before_access(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'test')
    with pytest.raises(EmbeddingError, match='embedding_shape_invalid'):
        experiment.retrieve_semantic(None, identity=model(), query_vector=[1.], snapshot_id='snapshot',
            repository_id=1, tenant_id=1, commit='a' * 40, full_name='fixture/repo', allow_synthetic=True)


def test_query_normalization_matches_declared_contract(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'test')
    with pytest.raises(EmbeddingError, match='query_normalization_invalid'):
        experiment.retrieve_semantic(None, identity=model(normalization='l2'), query_vector=[1., 1.],
            snapshot_id='snapshot', repository_id=1, tenant_id=1, commit='a' * 40,
            full_name='fixture/repo', allow_synthetic=True)


def test_semantic_reuses_existing_search_and_scoped_fingerprint(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'test')
    calls = []
    file = SimpleNamespace(id='file', snapshot_id='snapshot', path='src/file.py', content_hash='a' * 64)
    chunk = SimpleNamespace(id='chunk', file_id='file', symbol='run', start_line=1, end_line=1,
                            source_text='def run(): pass\n')
    class DB:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
        def execute(self, stmt): calls.append(str(stmt))
        def scalar(self, stmt):
            return 1 if 'count(' in str(stmt).lower() else 'fixture/repo'
    monkeypatch.setattr(experiment, 'validate_snapshot', lambda _db, **kw: calls.append(kw))
    def search(_db, **kw):
        calls.append(kw)
        return [(chunk, file, .1)]
    monkeypatch.setattr(experiment, 'search_vectors', search)
    args = dict(identity=model(), query_vector=[1., 0.], snapshot_id='snapshot', repository_id=1,
                tenant_id=2, commit='a' * 40, full_name='fixture/repo', allow_synthetic=True)
    result = experiment.retrieve_semantic(DB, **args)
    assert result.identity == args['identity'] and result.eligible_chunks == 1
    assert result.scope == scope()
    assert result.candidates[0].chunk_id == 'chunk' and result.candidates[0].query_id == 'phase3c_semantic'
    assert calls[-1]['expected_chunks'] == 1 and calls[-1]['provider'] == args['identity']
    assert result == experiment.retrieve_semantic(DB, **args)


def test_missing_or_wrong_repository_fails_closed(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'test')
    monkeypatch.setattr(experiment, 'validate_snapshot', lambda *_a, **_k: None)
    class DB:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
        def execute(self, _stmt): pass
        def scalar(self, _stmt): return 'different/repo'
    with pytest.raises(SnapshotUnavailable):
        experiment.retrieve_semantic(DB, identity=model(), query_vector=[1., 0.], snapshot_id='snapshot',
            repository_id=1, tenant_id=2, commit='a' * 40, full_name='fixture/repo', allow_synthetic=True)


def test_fusion_records_sources_and_deterministic_ties():
    shared = candidate('shared', 'c.py')
    left = candidate('z', 'a.py')
    right = candidate('a', 'b.py')
    result = experiment._fuse_rankings({'lexical': [left, shared], 'symbol': [right, shared],
                                       'semantic': [shared]})
    assert [x.candidate.chunk_id for x in result] == ['shared', 'z', 'a']
    assert result[0].source_ranks == (('lexical', 2), ('symbol', 2), ('semantic', 1))


def test_fusion_rejects_conflicting_identity_and_missing_semantics():
    original = candidate('id')
    with pytest.raises(ValueError, match='conflicting_candidate'):
        experiment._fuse_rankings({'lexical': [original], 'semantic': [replace(original, chunk_fingerprint='0' * 64)]})
    with pytest.raises(ValueError, match='invalid_fusion'):
        experiment._fuse_rankings({'lexical': [original], 'semantic': None})
    with pytest.raises(ValueError, match='invalid_fusion'):
        experiment._fuse_rankings({'semantic': []}, limit=21)


@pytest.mark.parametrize('version,components', [
    ('p3c-semantic-v1', {}),
    ('p3c-lex-sem-rrf-v1', {'lexical': [candidate('lexical')]}),
    ('p3c-lex-sym-sem-rrf-v1', {'lexical': [candidate('lexical')], 'symbol': [candidate('symbol')]}),
])
def test_named_variants_preserve_model_identity(version, components, monkeypatch):
    assert len(version) <= 30
    semantic = experiment.SemanticResult((candidate('semantic'),), model(), 1, scope())
    monkeypatch.setattr(experiment, 'fuse_rankings',
        lambda _factory, rankings, *, scope, limit, k: experiment._fuse_rankings(rankings, limit=limit, k=k))
    result = experiment.build_variant(None, version, scope=scope(), semantic=semantic, **components)
    assert result.version == version and result.identity == semantic.identity
    assert result.scope == semantic.scope
    assert len(result.results) == 1 + len(components)
    assert any(('semantic', 1) in hit.source_ranks for hit in result.results)


def test_unknown_and_incomplete_variants_fail_instead_of_falling_back():
    semantic = experiment.SemanticResult((candidate('semantic'),), model(), 1, scope())
    with pytest.raises(ValueError, match='unknown_variant'):
        experiment.build_variant(None, 'future-variant', scope=scope(), semantic=semantic)
    with pytest.raises(EmbeddingError, match='embeddings_incomplete'):
        experiment.build_variant(None, 'p3c-lex-sem-rrf-v1', scope=scope(), semantic=None,
                                 lexical=[candidate('lexical')])
    with pytest.raises(ValueError, match='missing_variant_component'):
        experiment.build_variant(None, 'p3c-lex-sem-rrf-v1', scope=scope(), semantic=semantic)
    with pytest.raises(ValueError, match='unexpected_variant_component'):
        experiment.build_variant(None, 'p3c-semantic-v1', scope=scope(), semantic=semantic, lexical=[])


def test_named_variant_rejects_wrong_semantic_scope_before_opening_database():
    semantic = experiment.SemanticResult((candidate('semantic'),), model(), 1, scope())
    with pytest.raises(ValueError, match='semantic_scope_mismatch'):
        experiment.build_variant(None, 'p3c-semantic-v1',
            scope=replace(scope(), snapshot_id='different'), semantic=semantic)


def test_large_vector_universe_fails_before_vector_scan(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'test')
    monkeypatch.setattr(experiment, 'validate_snapshot', lambda *_a, **_k: None)
    monkeypatch.setattr(experiment, 'search_vectors', lambda *_a, **_k: pytest.fail('vector scan started'))
    class DB:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
        def execute(self, _stmt): pass
        def scalar(self, stmt): return 1001 if 'count(' in str(stmt).lower() else 'fixture/repo'
    with pytest.raises(EmbeddingError, match='resource_budget_exceeded'):
        experiment.retrieve_semantic(DB, identity=model(dimensions=2000), query_vector=[1.] * 2000,
            snapshot_id='snapshot', repository_id=1, tenant_id=1, commit='a' * 40,
            full_name='fixture/repo', allow_synthetic=True)

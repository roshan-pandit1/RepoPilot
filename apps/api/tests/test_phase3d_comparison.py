"""Controlled vectors and stubs check plumbing only, not retrieval quality."""
from types import SimpleNamespace

import pytest

from app.evaluation import phase3d_comparison as comparison
from app.evaluation.phase3c_semantic import ModelIdentity, SourceScope
from app.modules.ingestion.embeddings import EmbeddingError
from app.modules.investigation.retrieval import Candidate


def fixture_data():
    scope = SourceScope('snapshot', 7, 11, 'a' * 40, 'example/repo')
    identity = ModelIdentity('fake', 'test', 'v1', 'a' * 40, 2, 'b' * 64, 'l2')
    lexical = Candidate('one', 'file', 'example.py', 'one', 1, 1, 'c' * 64, 'q', 'h', 1, 0)
    semantic = Candidate('two', 'file', 'example.py', 'two', 2, 2, 'd' * 64, 'q', 'h', 1, 0)
    return scope, identity, lexical, semantic


def test_five_variants_are_counterbalanced_without_labels_or_inference(monkeypatch):
    scope, identity, lex, sem = fixture_data()
    calls = []
    monkeypatch.setattr(comparison, 'build_queries_for_version',
                        lambda version, title, body, *args: calls.append(('query', version, title, body)) or ['q'])
    monkeypatch.setattr(comparison, 'retrieve_candidates', lambda factory, **kw: [lex])
    monkeypatch.setattr(comparison, 'retrieve_symbols', lambda factory, **kw: [lex])

    def retrieve(factory, **kw):
        assert kw['query_vector'] == [1.0, 0.0]
        assert kw['identity'] == identity and kw['allow_synthetic']
        assert kw['snapshot_id'] == scope.snapshot_id
        calls.append(('semantic',))
        return SimpleNamespace(candidates=(sem,))

    def fusion(factory, version, **kw):
        assert kw['scope'] == scope and kw['lexical'] == [lex]
        assert (kw['symbol'] == [lex]) == (version == 'p3c-lex-sym-sem-rrf-v1')
        return SimpleNamespace(results=(SimpleNamespace(candidate=sem), SimpleNamespace(candidate=lex)))

    monkeypatch.setattr(comparison, 'retrieve_semantic', retrieve)
    monkeypatch.setattr(comparison, 'build_variant', fusion)
    cases = [{'id': 'one', 'title': 'title', 'body': 'body', 'expected': 'must not be a query'}]
    results = comparison.compare(object(), cases, scope=scope, identity=identity,
                                 query_vectors={'one': [1.0, 0.0]}, repetitions=5,
                                 allow_synthetic=True)
    assert len(results) == 25
    assert len([item for item in calls if item == ('semantic',)]) == 15
    assert all(item[2:] == ('title', 'body') for item in calls if item[0] == 'query')
    for name in {row['variant'] for row in results}:
        rows = [row for row in results if row['variant'] == name]
        assert len(rows) == 5 and sorted(row['order'] for row in rows) == list(range(5))
        assert all(row['latency_ms'] >= 0 for row in rows)
    assert {row['variant'] for row in results} == {
        'terms-v2', 'lexical-symbol-rrf-v1', 'p3c-semantic-v1',
        'p3c-lex-sem-rrf-v1', 'p3c-lex-sym-sem-rrf-v1'}


def test_missing_extra_and_invalid_vectors_fail_before_retrieval(monkeypatch):
    scope, identity, *_ = fixture_data()
    cases = [{'id': 'one', 'title': 'title', 'body': 'body'}]
    monkeypatch.setattr(comparison, 'retrieve_candidates', lambda *_a, **_k: pytest.fail('unexpected retrieval'))
    with pytest.raises(ValueError, match='phase3d_query_vectors_mismatch'):
        comparison.compare(None, cases, scope=scope, identity=identity, query_vectors={})
    with pytest.raises(ValueError, match='phase3d_query_vectors_mismatch'):
        comparison.compare(None, cases, scope=scope, identity=identity,
                           query_vectors={'one': [1, 0], 'extra': [1, 0]})
    with pytest.raises(EmbeddingError):
        comparison.compare(None, cases, scope=scope, identity=identity, query_vectors={'one': [float('nan'), 0]})


def test_semantic_failure_cannot_become_lexical_only_fallback(monkeypatch):
    scope, identity, lex, _ = fixture_data()
    monkeypatch.setattr(comparison, 'retrieve_candidates', lambda *_a, **_k: [lex])
    monkeypatch.setattr(comparison, 'retrieve_symbols', lambda *_a, **_k: [lex])
    monkeypatch.setattr(comparison, 'retrieve_semantic',
                        lambda *_a, **_k: (_ for _ in ()).throw(EmbeddingError('embeddings_incomplete')))
    with pytest.raises(EmbeddingError, match='embeddings_incomplete'):
        comparison.compare(None, [{'id': 'one', 'title': 'title', 'body': 'body'}],
                           scope=scope, identity=identity, query_vectors={'one': [1.0, 0.0]})


def test_synthetic_vectors_remain_rejected_outside_test_mode(monkeypatch):
    scope, identity, lex, _ = fixture_data()
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setattr(comparison, 'retrieve_candidates', lambda *_a, **_k: [lex])
    monkeypatch.setattr(comparison, 'retrieve_symbols', lambda *_a, **_k: [lex])
    with pytest.raises(EmbeddingError, match='phase3c_synthetic_not_enabled'):
        comparison.compare(None, [{'id': 'one', 'title': 'title', 'body': 'body'}],
                           scope=scope, identity=identity, query_vectors={'one': [1.0, 0.0]},
                           allow_synthetic=True)


def test_observer_wraps_each_retrieval_trial(monkeypatch):
    scope, identity, lex, sem = fixture_data()
    monkeypatch.setattr(comparison, 'retrieve_candidates', lambda *_a, **_k: [lex])
    monkeypatch.setattr(comparison, 'retrieve_symbols', lambda *_a, **_k: [lex])
    monkeypatch.setattr(comparison, 'retrieve_semantic', lambda *_a, **_k: SimpleNamespace(candidates=(sem,)))
    monkeypatch.setattr(comparison, 'build_variant', lambda *_a, **_k: SimpleNamespace(
        results=(SimpleNamespace(candidate=sem),)))
    seen = []
    def observer(name, case, function):
        seen.append((name, case['id']))
        return function(case)
    results = comparison.compare(None, [{'id': 'one', 'title': 'title', 'body': 'body'}],
        scope=scope, identity=identity, query_vectors={'one': [1.0, 0.0]},
        repetitions=1, allow_synthetic=True, observer=observer)
    assert len(seen) == 5 and {name for name, _ in seen} == {row['variant'] for row in results}

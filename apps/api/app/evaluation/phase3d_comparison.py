"""Offline five-way comparison using supplied vectors, never model inference.

Caller must authorize the snapshot, generate vectors under an approved process,
verify source/citation integrity before reporting, and preserve results privately.
Direct trial timings exclude query embedding. No production path imports this module.
"""
from __future__ import annotations

from app.evaluation.phase3b_fusion import fuse_candidates
from app.evaluation.phase3b_symbol import retrieve_symbols
from app.evaluation.phase3c_semantic import ModelIdentity, SourceScope, build_variant, retrieve_semantic
from app.evaluation.phase3c_timing import measure
from app.modules.ingestion.embeddings import validate_vectors
from app.modules.investigation.query_builder import build_queries_for_version
from app.modules.investigation.retrieval import retrieve_candidates


def compare(factory, cases, *, scope: SourceScope, identity: ModelIdentity, query_vectors: dict,
            repetitions: int = 3, seed: int = 3103, allow_synthetic: bool = False, observer=None):
    """Return raw paired trials A-E; only issue title/body reach lexical retrievers.

    Vectors must be precomputed from the same case input by the caller. This cannot
    prove model execution or query/vector correspondence. Missing vectors fail the
    complete comparison; no lexical fallback is substituted for semantic results.
    """
    if (not isinstance(scope, SourceScope) or not isinstance(identity, ModelIdentity)
            or not isinstance(cases, list) or not 1 <= len(cases) <= 100
            or not isinstance(query_vectors, dict) or type(allow_synthetic) is not bool
            or (observer is not None and not callable(observer))):
        raise ValueError('phase3d_invalid_comparison')
    ids = [case.get('id') if isinstance(case, dict) else None for case in cases]
    if (any(not isinstance(case_id, str) or not case_id for case_id in ids)
            or len(set(ids)) != len(ids) or set(ids) != set(query_vectors)):
        raise ValueError('phase3d_query_vectors_mismatch')
    # Copy and validate before any timed retrieval; callers cannot mutate vectors
    # during the run, and embedding time is not included in retrieval timings.
    vectors = {case_id: tuple(validate_vectors([query_vectors[case_id]], 1, identity.dimensions)[0])
               for case_id in ids}
    scoped = {'snapshot_id': scope.snapshot_id, 'repository_id': scope.repository_id,
              'tenant_id': scope.tenant_id, 'commit': scope.commit, 'full_name': scope.full_name}

    def lexical(case):
        queries = build_queries_for_version('terms-v2', case['title'], case['body'], [], 3)
        return retrieve_candidates(factory, queries=queries, **scoped, per_query_limit=10,
                                   evidence_limit=20, ranking_context=(case['title'], case['body']))

    def symbols(case):
        return retrieve_symbols(factory, title=case['title'], body=case['body'], **scoped, limit=20)

    def semantic(case):
        return retrieve_semantic(factory, identity=identity, query_vector=list(vectors[case['id']]),
                                 **scoped, limit=20, allow_synthetic=allow_synthetic)

    def mixed(case, version, *, include_symbols):
        left, right = lexical(case), symbols(case) if include_symbols else None
        result = build_variant(factory, version, scope=scope, semantic=semantic(case),
                               lexical=left, symbol=right, limit=20, k=60)
        return [item.candidate for item in result.results]

    variants = {
        'terms-v2': lexical,
        'lexical-symbol-rrf-v1': lambda case: fuse_candidates(lexical(case), symbols(case), limit=20, k=60),
        'p3c-semantic-v1': lambda case: list(semantic(case).candidates),
        'p3c-lex-sem-rrf-v1': lambda case: mixed(case, 'p3c-lex-sem-rrf-v1', include_symbols=False),
        'p3c-lex-sym-sem-rrf-v1': lambda case: mixed(case, 'p3c-lex-sym-sem-rrf-v1', include_symbols=True),
    }
    if observer is not None:
        # Experimental instrumentation only. The observer must invoke the
        # supplied function exactly once and propagate its results and failures.
        def observe(name, fn):
            return lambda case: observer(name, case, fn)
        variants = {name: observe(name, fn) for name, fn in variants.items()}
    return measure(cases, variants, repetitions=repetitions, seed=seed)

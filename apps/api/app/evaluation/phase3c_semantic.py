"""Offline experimental pgvector retrieval and fusion; not an application route.

Caller authorization and publication-time rechecks remain mandatory. This
module accepts an already-created query vector and never invokes a provider.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
import re

from sqlalchemy import func, select, text

from app.domain.models import CodeChunk, IndexedFile, Repository
from app.modules.ingestion.citations import github_citation
from app.modules.ingestion.embeddings import EmbeddingError, validate_vectors
from app.modules.ingestion.rank_fusion import reciprocal_rank_fusion
from app.modules.ingestion.semantic_search import search_vectors
from app.modules.investigation.retrieval import Candidate, SnapshotUnavailable, fingerprint_chunk, validate_snapshot

MAX_VECTOR_SCALARS = 2_000_000
VARIANTS = {
    'p3c-semantic-v1': ('semantic',),
    'p3c-lex-sem-rrf-v1': ('lexical', 'semantic'),
    'p3c-lex-sym-sem-rrf-v1': ('lexical', 'symbol', 'semantic'),
}


@dataclass(frozen=True)
class SourceScope:
    """Source identity to revalidate at fusion and again before publication."""

    snapshot_id: str
    repository_id: int
    tenant_id: int
    commit: str
    full_name: str

    def __post_init__(self):
        if (not isinstance(self.snapshot_id, str) or not 1 <= len(self.snapshot_id) <= 36
                or type(self.repository_id) is not int or self.repository_id <= 0
                or type(self.tenant_id) is not int or self.tenant_id <= 0
                or not isinstance(self.commit, str) or not re.fullmatch(r'[a-f0-9]{40}', self.commit)
                or not isinstance(self.full_name, str)):
            raise ValueError('phase3c_invalid_source_scope')
        try:
            github_citation(self.full_name, self.commit, 'fixture.py', 1, 1)
        except ValueError:
            raise ValueError('phase3c_invalid_source_scope') from None


@dataclass(frozen=True)
class ModelIdentity:
    """Identity-only contract; deliberately has no model-loading or inference API."""

    provider: str
    model: str
    version: str
    revision: str
    dimensions: int
    contract: str
    normalization: str

    def __post_init__(self):
        if (self.provider not in {'fake', 'local-onnx'}
                or any(not isinstance(value, str) or not value.strip() or len(value) > maximum
                       for value, maximum in ((self.model, 150), (self.version, 80), (self.revision, 80)))
                or type(self.dimensions) is not int or not 1 <= self.dimensions <= 2000
                or not isinstance(self.contract, str) or not re.fullmatch(r'[a-f0-9]{64}', self.contract)
                or self.normalization not in {'none', 'l2'}):
            raise ValueError('phase3c_invalid_model_identity')


@dataclass(frozen=True)
class SemanticResult:
    candidates: tuple[Candidate, ...]
    identity: ModelIdentity
    eligible_chunks: int
    scope: SourceScope
    version: str = 'semantic-exact-v1'


def retrieve_semantic(factory, *, identity: ModelIdentity, query_vector: list[float],
                      snapshot_id: str, repository_id: int, tenant_id: int, commit: str,
                      full_name: str, limit: int = 20, allow_synthetic: bool = False) -> SemanticResult:
    """Use existing exact pgvector search; reject missing or stale source vectors.

    A snapshot with blank/unsupported chunks may produce an explicit incomplete
    error rather than a partial success. The count and scan each have a 3-second
    PostgreSQL statement limit; this is not a total process or connection timeout.
    Synthetic vectors require both explicit opt-in and test mode.
    """
    if (not isinstance(identity, ModelIdentity) or type(limit) is not int or not 1 <= limit <= 20
            or type(allow_synthetic) is not bool):
        raise ValueError('phase3c_invalid_request')
    if identity.provider == 'fake' and not (allow_synthetic and os.environ.get('APP_ENV') == 'test'):
        raise EmbeddingError('phase3c_synthetic_not_enabled')
    vector = validate_vectors([query_vector], 1, identity.dimensions)[0]
    if identity.normalization == 'l2' and not math.isclose(math.hypot(*vector), 1.0, abs_tol=1e-5):
        raise EmbeddingError('embedding_query_normalization_invalid')
    fingerprint = hashlib.sha256(json.dumps({'model': [identity.provider, identity.model, identity.version,
        identity.revision, identity.dimensions, identity.contract, identity.normalization], 'vector': vector},
        sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    with factory() as db:
        if db.get_bind().dialect.name != 'postgresql':
            raise ValueError('PostgreSQL vector search required')
        db.execute(text("SET LOCAL statement_timeout = '3s'"))
        validate_snapshot(db, snapshot_id=snapshot_id, repository_id=repository_id,
                          tenant_id=tenant_id, commit=commit)
        name = db.scalar(select(Repository.full_name).where(Repository.id == repository_id,
            Repository.tenant_id == tenant_id, Repository.enabled.is_(True)))
        if name != full_name:
            raise SnapshotUnavailable()
        # PostgreSQL's space class may conservatively disagree with Python's
        # Unicode strip: any difference causes incomplete-embedding failure.
        count = db.scalar(select(func.count(CodeChunk.id)).join(IndexedFile, CodeChunk.file_id == IndexedFile.id)
            .where(CodeChunk.repository_id == repository_id, CodeChunk.tenant_id == tenant_id,
                   IndexedFile.repository_id == repository_id, IndexedFile.tenant_id == tenant_id,
                   IndexedFile.snapshot_id == snapshot_id, CodeChunk.source_text.op('~')(r'[^[:space:]]')))
        if not count or count > 10_000:
            raise EmbeddingError('embeddings_incomplete')
        if count * identity.dimensions > MAX_VECTOR_SCALARS:
            raise EmbeddingError('semantic_resource_budget_exceeded')
        rows = search_vectors(db, repository_id=repository_id, tenant_id=tenant_id, snapshot_id=snapshot_id,
                              provider=identity, query_vector=vector, limit=limit, expected_chunks=count)
        if not rows:
            raise EmbeddingError('embeddings_incomplete')
        candidates = tuple(Candidate(chunk.id, file.id, file.path, chunk.symbol, chunk.start_line,
            chunk.end_line, fingerprint_chunk(chunk, file), 'phase3c_semantic', fingerprint, rank, 0)
            for rank, (chunk, file, _distance) in enumerate(rows, 1))
    return SemanticResult(candidates, identity, count,
                          SourceScope(snapshot_id, repository_id, tenant_id, commit, full_name))


@dataclass(frozen=True)
class FusedResult:
    candidate: Candidate
    source_ranks: tuple[tuple[str, int], ...]
    version: str = 'phase3c-rrf-v1'


def _fuse_rankings(rankings: dict[str, list[Candidate]], *, limit: int = 20, k: int = 60) -> list[FusedResult]:
    """Pure RRF helper; its input has no independently verified source scope."""
    if (not isinstance(rankings, dict) or not 1 <= len(rankings) <= 3
            or not set(rankings).issubset({'lexical', 'symbol', 'semantic'})
            or type(limit) is not int or not 1 <= limit <= 20 or type(k) is not int or not 1 <= k <= 1000):
        raise ValueError('phase3c_invalid_fusion')
    lookup, source_ranks = {}, {}
    lists = []
    for name in ('lexical', 'symbol', 'semantic'):
        if name not in rankings:
            continue
        candidates = rankings[name]
        if not isinstance(candidates, list) or len(candidates) > 20:
            raise ValueError('phase3c_invalid_fusion')
        seen = set()
        for rank, item in enumerate(candidates, 1):
            if not isinstance(item, Candidate):
                raise ValueError('phase3c_invalid_candidate')
            if item.chunk_id in seen:
                continue
            seen.add(item.chunk_id)
            prior = lookup.get(item.chunk_id)
            if prior is not None and (prior.file_id, prior.path, prior.symbol, prior.start_line, prior.end_line,
                                      prior.chunk_fingerprint) != (item.file_id, item.path, item.symbol,
                                      item.start_line, item.end_line, item.chunk_fingerprint):
                raise ValueError('phase3c_conflicting_candidate')
            lookup.setdefault(item.chunk_id, item)
            source_ranks.setdefault(item.chunk_id, []).append((name, rank))
        lists.append([item.chunk_id for item in candidates])
    scores = reciprocal_rank_fusion(lists, k=k)
    ordered = sorted(scores, key=lambda row: (-row[1], lookup[row[0]].path, lookup[row[0]].start_line,
                                              lookup[row[0]].end_line, row[0]))[:limit]
    return [FusedResult(lookup[key], tuple(source_ranks[key])) for key, _ in ordered]


def fuse_rankings(factory, rankings: dict[str, list[Candidate]], *, scope: SourceScope,
                  limit: int = 20, k: int = 60) -> list[FusedResult]:
    """Fuse only candidates currently verified against one scoped snapshot.

    Caller authorization and a final recheck before publication remain required.
    The source/rank claims are not cryptographically authenticated by this check.
    """
    if not isinstance(scope, SourceScope):
        raise ValueError('phase3c_invalid_source_scope')
    # Validate bounds, types, duplicates, and conflicts before opening the database.
    fused = _fuse_rankings(rankings, limit=limit, k=k)
    supplied = [item for values in rankings.values() for item in values]
    ids = {item.chunk_id for item in supplied}
    with factory() as db:
        if db.get_bind().dialect.name == 'postgresql':
            db.execute(text("SET LOCAL statement_timeout = '3s'"))
        validate_snapshot(db, snapshot_id=scope.snapshot_id, repository_id=scope.repository_id,
                          tenant_id=scope.tenant_id, commit=scope.commit)
        name = db.scalar(select(Repository.full_name).where(Repository.id == scope.repository_id,
            Repository.tenant_id == scope.tenant_id, Repository.enabled.is_(True)))
        if name != scope.full_name:
            raise SnapshotUnavailable()
        rows = db.execute(select(CodeChunk, IndexedFile).join(IndexedFile, CodeChunk.file_id == IndexedFile.id)
            .where(CodeChunk.id.in_(ids), CodeChunk.repository_id == scope.repository_id,
                CodeChunk.tenant_id == scope.tenant_id, IndexedFile.repository_id == scope.repository_id,
                IndexedFile.tenant_id == scope.tenant_id, IndexedFile.snapshot_id == scope.snapshot_id)).all()
        actual = {chunk.id: (chunk, file) for chunk, file in rows}
        if set(actual) != ids:
            raise ValueError('phase3c_foreign_or_missing_candidate')
        for item in supplied:
            chunk, file = actual[item.chunk_id]
            if ((item.file_id, item.path, item.symbol, item.start_line, item.end_line, item.chunk_fingerprint)
                    != (file.id, file.path, chunk.symbol, chunk.start_line, chunk.end_line,
                        fingerprint_chunk(chunk, file))
                    or chunk.file_id != file.id or not chunk.source_text.strip() or chunk.start_line < 1
                    or chunk.end_line < chunk.start_line
                    or len(chunk.source_text.splitlines()) != chunk.end_line - chunk.start_line + 1):
                raise ValueError('phase3c_candidate_integrity_failed')
            try:
                github_citation(scope.full_name, scope.commit, file.path, chunk.start_line, chunk.end_line)
            except ValueError:
                raise ValueError('phase3c_candidate_integrity_failed') from None
    return fused


@dataclass(frozen=True)
class VariantResult:
    version: str
    identity: ModelIdentity
    scope: SourceScope
    results: tuple[FusedResult, ...]


def build_variant(factory, version: str, *, scope: SourceScope, semantic: SemanticResult,
                  lexical: list[Candidate] | None = None,
                  symbol: list[Candidate] | None = None, limit: int = 20, k: int = 60) -> VariantResult:
    """Construct only the frozen experimental variants, retaining model identity.

    Missing semantic input is an explicit failure, never a lexical-only fallback.
    Baseline `terms-v2` and the 3B lexical+symbol experiment remain separate.
    """
    if not isinstance(version, str) or version not in VARIANTS:
        raise ValueError('phase3c_unknown_variant')
    if not isinstance(semantic, SemanticResult):
        raise EmbeddingError('embeddings_incomplete')
    if not isinstance(scope, SourceScope) or semantic.scope != scope:
        raise ValueError('phase3c_semantic_scope_mismatch')
    components = {'semantic': list(semantic.candidates), 'lexical': lexical, 'symbol': symbol}
    required = VARIANTS[version]
    if any(not isinstance(components[name], list) for name in required):
        raise ValueError('phase3c_missing_variant_component')
    if any(components[name] is not None for name in ('lexical', 'symbol') if name not in required):
        raise ValueError('phase3c_unexpected_variant_component')
    result = fuse_rankings(factory, {name: components[name] for name in required}, scope=scope, limit=limit, k=k)
    return VariantResult(version, semantic.identity, scope, tuple(result))

"""Opt-in fusion and same-file context; never used by production retrieval.

The caller is responsible for authorizing the repository. This module repeats
the snapshot ownership and publication checks and validates all seed metadata
before reading neighboring chunks. Adjacency is not a call graph relationship.
"""
from __future__ import annotations

from time import monotonic

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.domain.models import CodeChunk, IndexedFile, Repository
from app.modules.ingestion.citations import github_citation
from app.modules.ingestion.rank_fusion import reciprocal_rank_fusion
from app.modules.investigation.retrieval import Candidate, SnapshotUnavailable, fingerprint_chunk, validate_snapshot


def _identity(item: Candidate):
    return (item.chunk_id, item.file_id, item.path, item.symbol, item.start_line,
            item.end_line, item.chunk_fingerprint)


def fuse_candidates(lexical: list[Candidate], symbols: list[Candidate], *,
                    limit: int = 20, k: int = 60) -> list[Candidate]:
    """Fuse ordered candidate lists with RRF; ties use path, line and ID.

    Duplicate chunk IDs must identify the same source metadata and fingerprint.
    If both sources contain an item its lexical provenance is retained. The
    two input lists are bounded independently; no source text is copied here.
    """
    if (type(limit) is not int or not 1 <= limit <= 30 or type(k) is not int or not 1 <= k <= 1000
            or not isinstance(lexical, list) or not isinstance(symbols, list)
            or len(lexical) > 30 or len(symbols) > 30):
        raise ValueError('phase3b_invalid_fusion_budget')
    by_id = {}
    for item in [*lexical, *symbols]:
        if not isinstance(item, Candidate):
            raise ValueError('phase3b_invalid_candidate')
        prior = by_id.get(item.chunk_id)
        if prior is not None and _identity(prior) != _identity(item):
            raise ValueError('phase3b_conflicting_candidate')
        by_id.setdefault(item.chunk_id, item)
    scores = reciprocal_rank_fusion([[x.chunk_id for x in lexical], [x.chunk_id for x in symbols]], k=k)
    ordered = sorted(scores, key=lambda row: (-row[1], by_id[row[0]].path,
                      by_id[row[0]].start_line, by_id[row[0]].end_line, row[0]))
    return [by_id[key] for key, _ in ordered[:limit]]


def expand_adjacent(factory, anchors: list[Candidate], *, snapshot_id: str, repository_id: int,
                    tenant_id: int, commit: str, full_name: str, limit: int = 6,
                    per_anchor: int = 2, anchor_limit: int = 4,
                    timeout_seconds: float = 1.0) -> list[Candidate]:
    """Return bounded, validated previous/next chunks of the top seed files.

    Only chunks from the same file, tenant, repository and validated snapshot
    are eligible. Time exhaustion and statement cancellation fail closed.
    Different files and inferred caller/callee edges are never traversed.
    """
    if (not isinstance(anchors, list) or len(anchors) > 30
            or any(not isinstance(x, Candidate) for x in anchors)
            or type(limit) is not int or not 0 <= limit <= 12
            or type(per_anchor) is not int or not 1 <= per_anchor <= 2
            or type(anchor_limit) is not int or not 1 <= anchor_limit <= 8
            or isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not 0.05 <= timeout_seconds <= 2.0):
        raise ValueError('phase3b_invalid_expansion_budget')
    if not limit or not anchors:
        return []
    deadline = monotonic() + timeout_seconds
    known = {item.chunk_id for item in anchors}
    results, examined = [], set()

    def bounded(db, statement):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError('phase3b_expansion_timeout')
        if db.bind.dialect.name == 'postgresql':
            # Transaction-local; parameterized to prevent changing persistent DB settings.
            db.execute(text("SELECT set_config('statement_timeout', :timeout, true)"),
                       {'timeout': str(max(1, int(remaining * 1000)))})
        try:
            value = db.execute(statement).first()
        except DBAPIError as exc:
            if getattr(exc.orig, 'sqlstate', None) == '57014':
                raise TimeoutError('phase3b_expansion_timeout') from None
            raise
        if monotonic() > deadline:
            raise TimeoutError('phase3b_expansion_timeout')
        return value

    with factory() as db:
        if db.bind.dialect.name == 'postgresql':
            db.execute(text("SELECT set_config('statement_timeout', :timeout, true)"),
                       {'timeout': str(max(1, int(timeout_seconds * 1000)))})
        try:
            validate_snapshot(db, snapshot_id=snapshot_id, repository_id=repository_id,
                              tenant_id=tenant_id, commit=commit)
        except DBAPIError as exc:
            if getattr(exc.orig, 'sqlstate', None) == '57014':
                raise TimeoutError('phase3b_expansion_timeout') from None
            raise
        if monotonic() > deadline:
            raise TimeoutError('phase3b_expansion_timeout')
        name = bounded(db, select(Repository.full_name).where(Repository.id == repository_id,
            Repository.tenant_id == tenant_id, Repository.enabled.is_(True)))
        if name is None or name[0] != full_name:
            raise SnapshotUnavailable()
        for anchor in anchors:
            if anchor.chunk_id in examined:
                continue
            if len(examined) >= anchor_limit or len(results) >= limit:
                break
            examined.add(anchor.chunk_id)
            scope = (CodeChunk.tenant_id == tenant_id, CodeChunk.repository_id == repository_id,
                     IndexedFile.tenant_id == tenant_id, IndexedFile.repository_id == repository_id,
                     IndexedFile.snapshot_id == snapshot_id)
            base = select(CodeChunk, IndexedFile).join(IndexedFile, CodeChunk.file_id == IndexedFile.id).where(*scope)
            row = bounded(db, base.where(CodeChunk.id == anchor.chunk_id))
            if row is None:
                raise ValueError('phase3b_foreign_or_missing_anchor')
            chunk, file = row
            actual = (chunk.id, file.id, file.path, chunk.symbol, chunk.start_line, chunk.end_line,
                      fingerprint_chunk(chunk, file))
            if _identity(anchor) != actual:
                raise ValueError('phase3b_anchor_mismatch')
            orders = ((CodeChunk.start_line < chunk.start_line, CodeChunk.start_line.desc()),
                      (CodeChunk.start_line > chunk.start_line, CodeChunk.start_line.asc()))
            for condition, order in orders[:per_anchor]:
                row = bounded(db, base.where(CodeChunk.file_id == file.id, condition)
                              .order_by(order, CodeChunk.id).limit(1))
                if row is None:
                    continue
                neighbor, owner = row
                if neighbor.id in known:
                    continue
                if (neighbor.start_line < 1 or neighbor.end_line < neighbor.start_line
                        or len(neighbor.source_text.splitlines()) != neighbor.end_line - neighbor.start_line + 1):
                    raise ValueError('phase3b_invalid_context_chunk')
                if not neighbor.source_text.strip():
                    continue
                try:
                    github_citation(full_name, commit, owner.path, neighbor.start_line, neighbor.end_line)
                except ValueError:
                    raise ValueError('phase3b_invalid_context_citation') from None
                known.add(neighbor.id)
                results.append(Candidate(neighbor.id, owner.id, owner.path, neighbor.symbol,
                    neighbor.start_line, neighbor.end_line, fingerprint_chunk(neighbor, owner),
                    'phase3b_context_adjacent', anchor.query_hash, len(results) + 1, 0))
                if len(results) >= limit:
                    break
    return results

"""Offline-only, bounded metadata retrieval; not registered as a production strategy.

The caller must authorize the repository and user. This path applies the same
tenant, repository, snapshot and commit fences as the production retriever.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

from sqlalchemy import case, func, literal, or_, select, text

from app.domain.models import CodeChunk, IndexedFile, Repository
from app.modules.ingestion.citations import github_citation
from app.modules.ingestion.code_selection import eligible_source_path
from app.modules.investigation.query_builder import _STOP, _UNTRUSTED_INSTRUCTION, _VAGUE
from app.modules.investigation.retrieval import Candidate, InvalidEvidence, SnapshotUnavailable, fingerprint_chunk, validate_snapshot

_IDENTIFIER = re.compile(r'(?<![A-Za-z0-9_])(?:[A-Za-z][A-Za-z0-9_]*\.)*[A-Za-z][A-Za-z0-9_]{2,63}(?![A-Za-z0-9_])')
_PATH = re.compile(r'(?<![A-Za-z0-9_.-])(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx)\b')
_WORD = re.compile(r'[A-Za-z][A-Za-z0-9]{2,39}')
_TOKEN_LIKE = re.compile(r'(?i)\b(?:github_pat_|ghp_|gho_|ghs_|ghu_|ghr_)[a-z0-9_]+\b')
_EXCLUDE = _STOP | _VAGUE | frozenset({'file', 'line', 'traceback', 'module', 'function', 'class',
                                       'should', 'returns', 'return', 'fails', 'issue', 'error'})


@dataclass(frozen=True)
class SymbolSignals:
    identifiers: tuple[str, ...]
    paths: tuple[str, ...]
    tokens: tuple[str, ...]


def extract_signals(title: str, body: str) -> SymbolSignals:
    """Extract only bounded issue text; labels, source and expected answers are not inputs."""
    if not isinstance(title, str) or not isinstance(body, str):
        raise ValueError('invalid_issue_text')
    clean = '\n'.join(line for line in (title[:1024] + '\n' + body[:4000]).splitlines()
                      if not _UNTRUSTED_INSTRUCTION.search(line))
    clean = _TOKEN_LIKE.sub(' ', clean)
    paths, identifiers, tokens = [], [], []
    for path in _PATH.findall(clean):
        if len(path) <= 250 and eligible_source_path(path) and path.lower() not in paths:
            paths.append(path.lower())
        if len(paths) == 4:
            break
    for token in _IDENTIFIER.findall(clean):
        last = token.rsplit('.', 1)[-1]
        if last.lower().startswith(('github_pat', 'ghp_', 'gho_', 'ghs_', 'ghu_', 'ghr_')):
            continue
        if ('_' in last or re.search(r'[a-z][A-Z]', last) or '.' in token
                or (len(last) >= 3 and last[0].isupper() and not last.isupper())):
            if last.lower() not in _EXCLUDE and last.lower() not in identifiers:
                identifiers.append(last.lower())
        if len(identifiers) == 8:
            break
    words = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', clean).replace('_', ' ')
    for word in _WORD.findall(words):
        word = word.lower()
        if word in _EXCLUDE or word.startswith(('githubpat', 'ghp', 'gho', 'ghs', 'ghu', 'ghr')):
            continue
        for suffix in ('ing', 'ed', 's'):
            if len(word) > len(suffix) + 3 and word.endswith(suffix):
                word = word[:-len(suffix)]
                break
        if word not in tokens:
            tokens.append(word)
        if len(tokens) == 16:
            break
    return SymbolSignals(tuple(identifiers), tuple(paths), tuple(tokens))


def symbol_statement(*, signals: SymbolSignals, tenant_id: int, repository_id: int,
                     snapshot_id: str, limit: int):
    """Generate a parameterized, deterministic metadata-only search statement."""
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError('invalid_symbol_limit')
    if (not isinstance(signals, SymbolSignals) or len(signals.identifiers) > 8
            or len(signals.paths) > 4 or len(signals.tokens) > 16
            or any(not re.fullmatch(r'[a-z][a-z0-9_]{2,63}', item) for item in signals.identifiers)
            or any(len(item) > 250 or item != item.lower() or not eligible_source_path(item)
                   for item in signals.paths)
            or any(not re.fullmatch(r'[a-z][a-z0-9]{2,39}', item) for item in signals.tokens)):
        raise ValueError('invalid_symbol_signals')
    symbol = func.lower(func.coalesce(CodeChunk.symbol, ''))
    path = func.lower(IndexedFile.path)
    weighted = []
    for identifier in signals.identifiers:
        weighted.append((symbol == identifier, 16))
    for source_path in signals.paths:
        weighted.append((path == source_path, 12))
    for token in signals.tokens:
        weighted.extend(((symbol.contains(token, autoescape=True), 4),
                         (path.contains(token, autoescape=True), 1)))
    score = literal(0)
    for match, weight in weighted:
        score = score + case((match, weight), else_=0)
    predicate = or_(*(match for match, _weight in weighted)) if weighted else literal(False)
    return (select(CodeChunk, IndexedFile, score.label('score')).join(IndexedFile,
        CodeChunk.file_id == IndexedFile.id).where(
        CodeChunk.tenant_id == tenant_id, CodeChunk.repository_id == repository_id,
        IndexedFile.tenant_id == tenant_id, IndexedFile.repository_id == repository_id,
        IndexedFile.snapshot_id == snapshot_id, predicate)
        .order_by(score.desc(), IndexedFile.path, CodeChunk.start_line, CodeChunk.id).limit(limit))


def retrieve_symbols(factory, *, title: str, body: str, snapshot_id: str, repository_id: int,
                     tenant_id: int, commit: str, full_name: str, limit: int = 20) -> list[Candidate]:
    """Return verified candidate metadata for an already authorized snapshot."""
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError('invalid_symbol_limit')
    signals = extract_signals(title, body)
    query_hash = hashlib.sha256(json.dumps([signals.identifiers, signals.paths, signals.tokens],
                                          separators=(',', ':')).encode()).hexdigest()
    with factory() as db:
        validate_snapshot(db, snapshot_id=snapshot_id, repository_id=repository_id,
                          tenant_id=tenant_id, commit=commit)
        actual_name = db.scalar(select(Repository.full_name).where(Repository.id == repository_id,
            Repository.tenant_id == tenant_id, Repository.enabled.is_(True)))
        if actual_name != full_name:
            raise SnapshotUnavailable()
        if db.bind.dialect.name != 'postgresql':
            raise InvalidEvidence('postgresql_required')
        if not any((signals.identifiers, signals.paths, signals.tokens)):
            return []
        db.execute(text("SET LOCAL statement_timeout = '3s'"))
        rows = db.execute(symbol_statement(signals=signals, tenant_id=tenant_id,
            repository_id=repository_id, snapshot_id=snapshot_id, limit=limit)).all()
        candidates = []
        for rank, (chunk, file, _score) in enumerate(rows, 1):
            if (file.snapshot_id != snapshot_id or not chunk.source_text.strip()
                    or len(chunk.source_text.splitlines()) != chunk.end_line - chunk.start_line + 1):
                raise InvalidEvidence('invalid_chunk')
            try:
                github_citation(full_name, commit, file.path, chunk.start_line, chunk.end_line)
            except ValueError:
                raise InvalidEvidence('invalid_citation') from None
            candidates.append(Candidate(chunk.id, file.id, file.path, chunk.symbol,
                chunk.start_line, chunk.end_line, fingerprint_chunk(chunk, file),
                'phase3b_symbol', query_hash, rank, 0))
        return candidates

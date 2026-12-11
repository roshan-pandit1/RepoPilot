from dataclasses import replace
from uuid import uuid4

import pytest

from app.domain.models import CodeChunk, CodeSnapshot, IndexedFile, Repository
from app.evaluation import phase3b_fusion
from app.evaluation.phase3b_fusion import expand_adjacent, fuse_candidates
from app.modules.investigation.retrieval import Candidate, SnapshotUnavailable, fingerprint_chunk
from test_auth_enrollment import github_auth  # noqa: F401
from test_issue_context import setup_issue


def candidate(key, path, line):
    return Candidate(key, 'file-' + key, path, 'function', line, line, 'f' * 64,
                     'query', 'a' * 64, 1, 0)


def test_rrf_rewards_agreement_and_ties_by_path_not_random_chunk_id():
    a, b, shared = candidate('z', 'a.py', 1), candidate('a', 'b.py', 1), candidate('s', 'c.py', 1)
    result = fuse_candidates([a, shared], [b, shared])
    assert [item.chunk_id for item in result] == ['s', 'z', 'a']
    assert fuse_candidates([a, shared], [b, shared]) == result


def test_rrf_rejects_conflicting_fingerprints_and_budgets():
    a = candidate('a', 'a.py', 1)
    with pytest.raises(ValueError, match='conflicting_candidate'):
        fuse_candidates([a], [replace(a, chunk_fingerprint='0' * 64)])
    with pytest.raises(ValueError, match='invalid_fusion_budget'):
        fuse_candidates([a] * 31, [])
    with pytest.raises(ValueError, match='invalid_fusion_budget'):
        fuse_candidates([], [], limit=31)


@pytest.fixture
def scope(client, factory, github_auth):  # noqa: F811
    setup_issue(client, github_auth)
    snapshot_id, file_id = str(uuid4()), str(uuid4())
    ids = [str(uuid4()) for _ in range(3)]
    commit = 'a' * 40
    with factory.begin() as db:
        repo = db.get(Repository, 902)
        tenant = repo.tenant_id
        db.add(CodeSnapshot(id=snapshot_id, repository_id=902, tenant_id=tenant,
                            commit_sha=commit, published=True))
        db.flush()
        file = IndexedFile(id=file_id, snapshot_id=snapshot_id, repository_id=902,
                           tenant_id=tenant, path='src/example.py', content_hash='b' * 64)
        db.add(file)
        db.flush()
        for index, ident in enumerate(ids, 1):
            db.add(CodeChunk(id=ident, file_id=file_id, repository_id=902, tenant_id=tenant,
                             symbol=f'function_{index}', start_line=index, end_line=index,
                             source_text=f'line_{index}\n'))
    with factory() as db:
        file = db.get(IndexedFile, file_id)
        middle = db.get(CodeChunk, ids[1])
        anchor = Candidate(middle.id, file.id, file.path, middle.symbol, middle.start_line,
                           middle.end_line, fingerprint_chunk(middle, file), 'query', 'a' * 64, 1, 0)
    return {'factory': factory, 'anchor': anchor, 'snapshot_id': snapshot_id,
            'repository_id': 902, 'tenant_id': tenant, 'commit': commit,
            'full_name': 'alice/public', 'ids': ids}


def run(scope, anchors=None, **kwargs):
    return expand_adjacent(scope['factory'], anchors if anchors is not None else [scope['anchor']],
                           **{key: scope[key] for key in ('snapshot_id', 'repository_id', 'tenant_id',
                                                         'commit', 'full_name')}, **kwargs)


def test_context_returns_only_neighbors_with_fingerprints_and_limits(scope):
    neighbors = run(scope)
    assert [x.chunk_id for x in neighbors] == [scope['ids'][0], scope['ids'][2]]
    assert all(x.query_id == 'phase3b_context_adjacent' and len(x.chunk_fingerprint) == 64 for x in neighbors)
    assert [x.chunk_id for x in run(scope, limit=1)] == [scope['ids'][0]]
    assert run(scope, limit=0) == []
    assert run(scope, [scope['anchor'], *neighbors]) == []


def test_context_rejects_tampered_and_cross_tenant_anchors(scope):
    with pytest.raises(ValueError, match='anchor_mismatch'):
        run(scope, [replace(scope['anchor'], path='src/forged.py')])
    foreign = {**scope, 'tenant_id': scope['tenant_id'] + 1}
    with pytest.raises(SnapshotUnavailable):
        run(foreign)
    with pytest.raises(ValueError, match='foreign_or_missing_anchor'):
        run(scope, [replace(scope['anchor'], chunk_id=str(uuid4()))])
    with pytest.raises(SnapshotUnavailable):
        run({**scope, 'full_name': 'forged/repository'})


def test_context_rejects_disabled_repository(scope):
    with scope['factory'].begin() as db:
        db.get(Repository, scope['repository_id']).enabled = False
    with pytest.raises(SnapshotUnavailable):
        run(scope)


def test_context_skips_whitespace_but_rejects_malformed_neighbor(scope):
    with scope['factory'].begin() as db:
        db.get(CodeChunk, scope['ids'][0]).source_text = '   \n'
    assert [x.chunk_id for x in run(scope)] == [scope['ids'][2]]
    with scope['factory'].begin() as db:
        db.get(CodeChunk, scope['ids'][0]).source_text = 'first\nsecond\n'
    with pytest.raises(ValueError, match='invalid_context_chunk'):
        run(scope)


def test_context_checks_wall_clock_budget(scope, monkeypatch):
    clock = iter((0.0, 1.0))
    monkeypatch.setattr(phase3b_fusion, 'monotonic', lambda: next(clock))
    with pytest.raises(TimeoutError, match='expansion_timeout'):
        run(scope, timeout_seconds=.05)

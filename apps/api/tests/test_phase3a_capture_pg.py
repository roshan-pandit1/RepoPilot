"""Opt-in direct terms-v2 capture over a new, explicitly marked PostgreSQL fixture.

This test is developer-labeled development data, not an independent holdout.
The caller must additionally enforce a local-only network boundary.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import time

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.domain.models import CodeChunk, IndexedFile, Repository
from app.evaluation.git_source import GitSource
from app.evaluation.issue_report import verify_dataset
from app.evaluation.retrieval import citation_valid
from app.modules.ingestion.citations import github_citation
from app.modules.ingestion.code_collect import collect_source
from app.modules.ingestion.code_persistence import publish_snapshot
from app.modules.ingestion.code_snapshot import plan_snapshot
from app.modules.investigation.query_builder import build_queries_for_version
from app.modules.investigation.retrieval import fingerprint_chunk, retrieve_candidates

from test_auth_enrollment import github_auth  # noqa: F401
from test_issue_context import setup_issue

DATASET_SHA256 = '416cbf9e46b9399cf78d118f581a882d16cf512da439d352d3af29674c447bf6'
IMPLEMENTATION = (
    'app/modules/investigation/query_builder.py',
    'app/modules/investigation/retrieval.py',
    'app/modules/investigation/ranking.py',
    'app/modules/ingestion/keyword_search.py',
    'app/modules/ingestion/code_chunking.py',
)


def _target_and_output():
    if os.environ.get('RP_PHASE3A_CAPTURE') != '1':
        pytest.skip('phase 3A capture requires a new marked PostgreSQL target and explicit opt-in')
    value = os.environ.get('RP_PHASE3A_DATABASE_URL', '')
    if value != os.environ.get('TEST_DATABASE_URL'):
        raise RuntimeError('phase3a_database_mismatch')
    try:
        url = make_url(value)
    except Exception:
        raise RuntimeError('phase3a_invalid_database') from None
    if not (url.drivername == 'postgresql+psycopg' and url.host == '127.0.0.1'
            and url.port and 1024 < url.port < 65536 and url.port != 5432
            and url.username == 'repopilot_fixture' and not url.query
            and re.fullmatch(r'repopilot_phase3a_[a-f0-9]{16}', url.database or '')):
        raise RuntimeError('phase3a_invalid_database')
    root = Path(__file__).resolve().parents[3]
    output = Path(os.environ.get('RP_PHASE3A_OUTPUT', ''))
    if not output.is_absolute() or not output.parent.is_dir() or output.resolve().is_relative_to(root):
        raise RuntimeError('phase3a_invalid_output')
    if output.exists() or output.is_symlink():
        raise RuntimeError('phase3a_output_already_exists')
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            identity = conn.execute(text("SELECT current_database(), current_user, "
                "shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname=current_database()")).one()
            count = conn.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname='public'")).scalar_one()
            if tuple(identity) != (url.database, url.username, 'repopilot-phase3a-disposable-v1') or count:
                raise RuntimeError('phase3a_database_not_empty_or_unmarked')
    finally:
        engine.dispose()
    return root, output


@pytest.fixture
def guarded_environment(monkeypatch, tmp_path):
    import sys

    url = 'postgresql+psycopg://repopilot_fixture@127.0.0.1:15432/repopilot_phase3a_0123456789abcdef'
    monkeypatch.setenv('RP_PHASE3A_CAPTURE', '1')
    monkeypatch.setenv('RP_PHASE3A_DATABASE_URL', url)
    monkeypatch.setenv('TEST_DATABASE_URL', url)
    monkeypatch.setenv('RP_PHASE3A_OUTPUT', str(tmp_path / 'capture.json'))

    def reject_connection(*args, **kwargs):
        raise AssertionError('guard opened a database connection')

    monkeypatch.setattr(sys.modules[__name__], 'create_engine', reject_connection)
    return url


def test_capture_disabled_before_opening_database(guarded_environment, monkeypatch):
    monkeypatch.delenv('RP_PHASE3A_CAPTURE')
    with pytest.raises(pytest.skip.Exception, match='explicit opt-in'):
        _target_and_output()


def test_capture_rejects_mismatched_database_before_connecting(guarded_environment, monkeypatch):
    monkeypatch.setenv('TEST_DATABASE_URL', guarded_environment + 'x')
    with pytest.raises(RuntimeError, match='phase3a_database_mismatch'):
        _target_and_output()


def test_capture_rejects_non_loopback_target_before_connecting(guarded_environment, monkeypatch):
    url = guarded_environment.replace('127.0.0.1', '192.0.2.1')
    monkeypatch.setenv('RP_PHASE3A_DATABASE_URL', url)
    monkeypatch.setenv('TEST_DATABASE_URL', url)
    with pytest.raises(RuntimeError, match='phase3a_invalid_database'):
        _target_and_output()


def test_capture_rejects_output_inside_repository_before_connecting(guarded_environment, monkeypatch):
    output = Path(__file__).resolve().parents[3] / 'phase3a-test-only.json'
    monkeypatch.setenv('RP_PHASE3A_OUTPUT', str(output))
    with pytest.raises(RuntimeError, match='phase3a_invalid_output'):
        _target_and_output()


def test_capture_terms_v2_development_fixture(request):
    # Do not request factory/client until after the identity and empty-schema checks:
    # the shared factory's teardown drops its tables.
    root, output = _target_and_output()
    client = request.getfixturevalue('client')
    factory = request.getfixturevalue('factory')
    github = request.getfixturevalue('github_auth')
    raw = (root / 'apps/api/evaluation/issue-report-v1.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == DATASET_SHA256
    dataset = json.loads(raw)
    provenance = verify_dataset(dataset, root)
    repo_name, commit = dataset['repository'], dataset['commit_sha']
    github.repositories = lambda token, installation_id: [
        {'id': 902, 'full_name': repo_name, 'private': False}
    ]
    setup_issue(client, github)
    source = GitSource(root, commit, repo_name)
    plan = plan_snapshot(source, '', repo_name)
    collection = collect_source(source, '', repo_name, plan)
    with factory.begin() as db:
        repo = db.get(Repository, 902)
        assert repo and repo.full_name == repo_name and repo.enabled
        snapshot = publish_snapshot(db, repo, plan, collection)
        snapshot_id, tenant = snapshot.id, repo.tenant_id
    entries = {entry['path']: entry for entry in source.entries}
    result = []
    for case in dataset['cases']:
        title, body = case['title'], case['body'][:4000]
        queries = build_queries_for_version('terms-v2', title, body, [], 3)
        start = time.perf_counter()
        candidates = retrieve_candidates(factory, queries=queries, snapshot_id=snapshot_id,
            repository_id=902, tenant_id=tenant, commit=commit, full_name=repo_name,
            per_query_limit=10, evidence_limit=20, ranking_context=(title, body))
        latency = (time.perf_counter() - start) * 1000
        items = []
        with factory() as db:
            for rank, candidate in enumerate(candidates, 1):
                chunk = db.get(CodeChunk, candidate.chunk_id)
                file = db.get(IndexedFile, candidate.file_id)
                assert chunk and file and chunk.file_id == file.id and file.snapshot_id == snapshot_id
                assert chunk.tenant_id == file.tenant_id == tenant
                assert chunk.repository_id == file.repository_id == 902
                assert fingerprint_chunk(chunk, file) == candidate.chunk_fingerprint
                assert (file.path, chunk.symbol, chunk.start_line, chunk.end_line) == (
                    candidate.path, candidate.symbol, candidate.start_line, candidate.end_line)
                entry = entries[file.path]
                blob = source.blob('', repo_name, entry['sha'], entry['size'])
                lines = blob.decode('utf-8').splitlines(keepends=True)
                assert hashlib.sha256(blob).hexdigest() == file.content_hash
                assert 1 <= chunk.start_line <= chunk.end_line <= len(lines)
                assert chunk.source_text == ''.join(lines[chunk.start_line - 1:chunk.end_line])
                item = {'rank': rank, 'chunk_id': chunk.id, 'path': file.path,
                        'symbol': chunk.symbol, 'start_line': chunk.start_line, 'end_line': chunk.end_line,
                        'commit_sha': commit, 'query_id': candidate.query_id,
                        'query_rank': candidate.query_rank,
                        'url': github_citation(repo_name, commit, file.path, chunk.start_line, chunk.end_line)}
                assert citation_valid(item, repo_name, commit)
                item['citation_valid'] = True
                items.append(item)
        result.append({'id': case['issue_id'], 'retrieval_status': ('ready' if items else
            'no_matches' if queries else 'no_usable_queries'), 'latency_ms': round(latency, 3),
            'queries': [{'id': q.id, 'sha256': hashlib.sha256(q.text.encode()).hexdigest()} for q in queries],
            'items': items})
    assert len(result) == 19
    document = {'version': 'phase3a-terms-v2-capture-v1', 'dataset_sha256': DATASET_SHA256,
        'dataset_split': 'development', 'label_provenance': 'developer-authored; in-sample',
        'repository': repo_name, 'source_commit': commit, 'source_tree_sha': provenance['source_tree_sha'],
        'implementation_commit': source._git('rev-parse', 'HEAD').decode().strip(),
        'implementation_sha256': {name: hashlib.sha256((root / 'apps/api' / name).read_bytes()).hexdigest()
                                  for name in IMPLEMENTATION},
        'snapshot_id': snapshot_id, 'snapshot_files': len(collection.files),
        'snapshot_chunks': sum(len(f.chunks) for f in collection.files),
        'configuration': {'query_version': 'terms-v2', 'query_limit': 3, 'per_query_limit': 10,
                          'evidence_limit': 20, 'statement_timeout_seconds': 3},
        'citation_checks': {'valid': sum(len(row['items']) for row in result), 'invalid': 0},
        'cases': result}
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(document, stream, indent=2, sort_keys=True)
        stream.write('\n')

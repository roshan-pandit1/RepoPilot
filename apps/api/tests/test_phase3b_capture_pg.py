"""Paired experimental retrieval capture; labels are used only after retrieval."""
import hashlib
import json
import os
import resource
import time

import pytest
from sqlalchemy import text

from app.domain.models import CodeChunk, IndexedFile, Repository
from app.evaluation.git_source import GitSource
from app.evaluation.issue_report import verify_dataset
from app.evaluation.issue_report_disposable import quiet_fixture_http_logs
from app.evaluation.retrieval import citation_valid
from app.modules.ingestion.citations import github_citation
from app.modules.ingestion.code_collect import collect_source
from app.modules.ingestion.code_persistence import publish_snapshot
from app.modules.ingestion.code_snapshot import plan_snapshot
from app.modules.investigation.query_builder import build_queries_for_version
from app.modules.investigation.retrieval import SnapshotUnavailable, fingerprint_chunk, retrieve_candidates
from evaluation.phase3a_scoring import aggregate, score_case
from evaluation.fixtures.phase3a_validate_manifest import MANIFEST, validate
from test_auth_enrollment import github_auth  # noqa: F401
from test_issue_context import setup_issue
from test_phase3a_capture_pg import DATASET_SHA256, _target_and_output


def test_paired_experimental_capture(request):
    from app.evaluation.phase3b_symbol import retrieve_symbols
    from app.evaluation.phase3b_fusion import expand_adjacent, fuse_candidates

    quiet_fixture_http_logs()
    root, output = _target_and_output()
    frozen = validate()
    raw = (root / 'apps/api/evaluation/issue-report-v1.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == DATASET_SHA256
    dataset = json.loads(raw)
    provenance = verify_dataset(dataset, root)
    manifest = json.loads(MANIFEST.read_bytes())
    expected = {row['case_id']: row for row in manifest['cases']}
    assert {row['issue_id'] for row in dataset['cases']} == set(expected)
    client = request.getfixturevalue('client')
    factory = request.getfixturevalue('factory')
    github = request.getfixturevalue('github_auth')
    repo_name, commit = dataset['repository'], dataset['commit_sha']
    github.repositories = lambda token, installation_id: [
        {'id': 902, 'full_name': repo_name, 'private': False}]
    setup_issue(client, github)
    source = GitSource(root, commit, repo_name)
    plan = plan_snapshot(source, '', repo_name)
    collection = collect_source(source, '', repo_name, plan)
    with factory.begin() as db:
        repo = db.get(Repository, 902)
        assert repo and repo.full_name == repo_name and repo.enabled
        snapshot = publish_snapshot(db, repo, plan, collection)
        snapshot_id, tenant = snapshot.id, repo.tenant_id
        database_info = {'postgresql': db.execute(text('show server_version')).scalar_one(),
            'pgvector': db.execute(text("select extversion from pg_extension where extname='vector'")).scalar_one(),
            'shared_buffers': db.execute(text('show shared_buffers')).scalar_one(),
            'work_mem': db.execute(text('show work_mem')).scalar_one()}
    entries = {entry['path']: entry for entry in source.entries}
    blob_cache = {}

    def serialize(candidates):
        output_items = []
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
                if file.path not in blob_cache:
                    blob_cache[file.path] = source.blob('', repo_name, entry['sha'], entry['size'])
                blob = blob_cache[file.path]
                lines = blob.decode('utf-8').splitlines(keepends=True)
                assert hashlib.sha256(blob).hexdigest() == file.content_hash
                assert 1 <= chunk.start_line <= chunk.end_line <= len(lines)
                assert chunk.source_text == ''.join(lines[chunk.start_line - 1:chunk.end_line])
                item = {'rank': rank, 'chunk_id': chunk.id, 'path': file.path,
                    'symbol': chunk.symbol, 'start_line': chunk.start_line, 'end_line': chunk.end_line,
                    'commit_sha': commit, 'query_id': candidate.query_id,
                    'query_rank': candidate.query_rank, 'fingerprint': candidate.chunk_fingerprint,
                    'url': github_citation(repo_name, commit, file.path, chunk.start_line, chunk.end_line)}
                assert citation_valid(item, repo_name, commit)
                item['citation_valid'] = True
                output_items.append(item)
        return output_items

    records = []
    for issue in dataset['cases']:
        title, body = issue['title'], issue['body'][:4000]
        queries = build_queries_for_version('terms-v2', title, body, [], 3)
        scoped = {'snapshot_id': snapshot_id, 'repository_id': 902, 'tenant_id': tenant,
                  'commit': commit, 'full_name': repo_name}

        def lexical():
            return retrieve_candidates(factory, queries=queries, **scoped, per_query_limit=10,
                evidence_limit=20, ranking_context=(title, body))

        def symbols():
            return retrieve_symbols(factory, title=title, body=body, **scoped, limit=20)

        if not records:
            anchor = lexical()
            assert anchor
            for invalid in ({**scoped, 'tenant_id': tenant + 1},
                            {**scoped, 'commit': '0' * 40},
                            {**scoped, 'full_name': 'forged/repository'}):
                with pytest.raises(SnapshotUnavailable):
                    retrieve_symbols(factory, title=title, body=body, **invalid, limit=20)
                with pytest.raises(SnapshotUnavailable):
                    expand_adjacent(factory, anchor, **invalid, limit=6)

        variants = {}
        for name in ('terms-v2', 'symbol-only-v1', 'lexical-symbol-rrf-v1', 'lexical-symbol-context-rrf-v1'):
            start, cpu = time.perf_counter(), time.process_time()
            highwater = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            counts = {}
            if name == 'terms-v2':
                ranked = lexical()
                counts['lexical'] = len(ranked)
            elif name == 'symbol-only-v1':
                ranked = symbols()
                counts['symbol'] = len(ranked)
            else:
                left, right = lexical(), symbols()
                counts.update(lexical=len(left), symbol=len(right))
                ranked = fuse_candidates(left, right, limit=20, k=60)
                if name == 'lexical-symbol-context-rrf-v1':
                    adjacent = expand_adjacent(factory, ranked, **scoped, limit=6, per_anchor=2,
                                               anchor_limit=4, timeout_seconds=1.0)
                    counts['adjacent'] = len(adjacent)
                    ranked = fuse_candidates(ranked, adjacent, limit=20, k=60)
            latency, cpu_ms = (time.perf_counter() - start) * 1000, (time.process_time() - cpu) * 1000
            peak_delta = max(0, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - highwater)
            variants[name] = {'latency_ms': round(latency, 3), 'process_cpu_ms': round(cpu_ms, 3),
                'process_highwater_delta_native_units': peak_delta, 'candidate_counts': counts,
                'items': serialize(ranked)}
        records.append({'id': issue['issue_id'], 'variants': variants})

    # No benchmark labels, paths or symbols were supplied to candidate generation.
    reports = {}
    for name in ('terms-v2', 'symbol-only-v1', 'lexical-symbol-rrf-v1', 'lexical-symbol-context-rrf-v1'):
        scored = []
        for row in records:
            case, variant = expected[row['id']], row['variants'][name]
            scored.append(score_case({'id': row['id'], 'category': case['category'],
                'relevance': case['labels'], 'judgment_complete': False,
                'expected_abstention': case['expected_abstention']},
                variant['items'], variant['latency_ms'], abstained=None))
        reports[name] = {'metrics': aggregate(scored), 'cases': scored}
    source_files = ('app/modules/investigation/query_builder.py', 'app/modules/investigation/retrieval.py',
        'app/modules/investigation/ranking.py', 'app/modules/ingestion/keyword_search.py',
        'app/modules/ingestion/code_chunking.py', 'app/modules/ingestion/rank_fusion.py',
        'app/evaluation/phase3b_symbol.py', 'app/evaluation/phase3b_fusion.py',
        'evaluation/phase3a_scoring.py', 'tests/test_phase3b_capture_pg.py')
    result = {'version': 'phase3b-paired-development-v1', 'dataset_manifest_sha256': frozen['manifest_sha256'],
        'split_sha256': frozen['split_sha256'], 'source_commit': commit,
        'source_tree_sha': provenance['source_tree_sha'], 'repository': repo_name,
        'implementation_commit': source._git('rev-parse', 'HEAD').decode().strip(),
        'implementation_sha256': {name: hashlib.sha256((root / 'apps/api' / name).read_bytes()).hexdigest()
                                  for name in source_files},
        'snapshot_id': snapshot_id, 'snapshot_files': len(collection.files),
        'snapshot_chunks': sum(len(f.chunks) for f in collection.files),
        'database': database_info,
        'dataset_split': 'development', 'independent_labels': 0, 'case_count': len(records),
        'limits': {'lexical_queries': 3, 'per_query': 10, 'evidence': 20, 'rrf_k': 60,
                   'context_max': 6, 'anchors': 4, 'per_anchor': 2, 'context_timeout_seconds': 1},
        'timing': 'sequential fixed variant order; direct retrieval only; cold-cache/order effects possible',
        'resource': 'process CPU and high-water RSS increments only; excludes PostgreSQL server memory/CPU',
        'cases': records, 'variants': reports}
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write('\n')

"""Real lexical comparison only; semantic quality remains blocked without approved inference."""
import hashlib
import json
import math
import os
import resource
import statistics
import sys

from sqlalchemy import text

from app.domain.models import CodeChunk, IndexedFile, Repository
from app.evaluation.git_source import GitSource
from app.evaluation.issue_report import verify_dataset
from app.evaluation.issue_report_disposable import quiet_fixture_http_logs
from app.evaluation.phase3b_fusion import fuse_candidates
from app.evaluation.phase3b_symbol import retrieve_symbols
from app.evaluation.phase3c_timing import measure
from app.evaluation.retrieval import citation_valid
from app.modules.ingestion.citations import github_citation
from app.modules.ingestion.code_collect import collect_source
from app.modules.ingestion.code_persistence import publish_snapshot
from app.modules.ingestion.code_snapshot import plan_snapshot
from app.modules.investigation.query_builder import build_queries_for_version
from app.modules.investigation.retrieval import fingerprint_chunk, retrieve_candidates
from evaluation.fixtures.phase3a_validate_manifest import MANIFEST, validate
from evaluation.phase3a_scoring import aggregate, score_case
from test_auth_enrollment import github_auth  # noqa: F401
from test_issue_context import setup_issue
from test_phase3a_capture_pg import DATASET_SHA256, _target_and_output


def test_counterbalanced_lexical_comparison(request):
    quiet_fixture_http_logs()
    root, output = _target_and_output()
    frozen = validate()
    raw = (root / 'apps/api/evaluation/issue-report-v1.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == DATASET_SHA256
    dataset = json.loads(raw)
    provenance = verify_dataset(dataset, root)
    expected = {row['case_id']: row for row in json.loads(MANIFEST.read_bytes())['cases']}
    cases = [{'id': row['issue_id'], 'title': row['title'], 'body': row['body'][:4000]}
             for row in dataset['cases']]
    assert {row['id'] for row in cases} == set(expected)
    client, factory, github = (request.getfixturevalue(name) for name in ('client', 'factory', 'github_auth'))
    name, commit = dataset['repository'], dataset['commit_sha']
    github.repositories = lambda token, installation_id: [{'id': 902, 'full_name': name, 'private': False}]
    setup_issue(client, github)
    source = GitSource(root, commit, name)
    plan = plan_snapshot(source, '', name)
    collection = collect_source(source, '', name, plan)
    with factory.begin() as db:
        repo = db.get(Repository, 902)
        assert repo and repo.full_name == name and repo.enabled
        snapshot = publish_snapshot(db, repo, plan, collection)
        snapshot_id, tenant = snapshot.id, repo.tenant_id
        database = {'postgresql': db.execute(text('show server_version')).scalar_one(),
                    'pgvector': db.execute(text("select extversion from pg_extension where extname='vector'")).scalar_one()}
    scoped = {'snapshot_id': snapshot_id, 'repository_id': 902, 'tenant_id': tenant,
              'commit': commit, 'full_name': name}

    def lexical(case):
        queries = build_queries_for_version('terms-v2', case['title'], case['body'], [], 3)
        return retrieve_candidates(factory, queries=queries, **scoped, per_query_limit=10,
            evidence_limit=20, ranking_context=(case['title'], case['body']))

    def combined(case):
        left = lexical(case)
        right = retrieve_symbols(factory, title=case['title'], body=case['body'], **scoped, limit=20)
        return fuse_candidates(left, right, limit=20, k=60)

    trials = measure(cases, {'terms-v2': lexical, 'lexical-symbol-rrf-v1': combined},
                     repetitions=3, seed=3103)
    entries = {entry['path']: entry for entry in source.entries}
    blobs, fingerprints, rank_orders = {}, {}, {}
    records = []
    for trial in trials:
        items = []
        with factory() as db:
            for rank, candidate in enumerate(trial['items'], 1):
                chunk, file = db.get(CodeChunk, candidate.chunk_id), db.get(IndexedFile, candidate.file_id)
                assert chunk and file and chunk.file_id == file.id and file.snapshot_id == snapshot_id
                assert chunk.tenant_id == file.tenant_id == tenant
                assert chunk.repository_id == file.repository_id == 902
                assert fingerprint_chunk(chunk, file) == candidate.chunk_fingerprint
                assert (file.path, chunk.symbol, chunk.start_line, chunk.end_line) == (
                    candidate.path, candidate.symbol, candidate.start_line, candidate.end_line)
                entry = entries[file.path]
                if file.path not in blobs:
                    blobs[file.path] = source.blob('', name, entry['sha'], entry['size'])
                blob = blobs[file.path]
                lines = blob.decode('utf-8').splitlines(keepends=True)
                assert hashlib.sha256(blob).hexdigest() == file.content_hash
                assert 1 <= chunk.start_line <= chunk.end_line <= len(lines)
                assert chunk.source_text == ''.join(lines[chunk.start_line - 1:chunk.end_line])
                item = {'rank': rank, 'chunk_id': chunk.id, 'path': file.path, 'symbol': chunk.symbol,
                        'start_line': chunk.start_line, 'end_line': chunk.end_line, 'commit_sha': commit,
                        'url': github_citation(name, commit, file.path, chunk.start_line, chunk.end_line),
                        'citation_valid': True, 'fingerprint': candidate.chunk_fingerprint}
                assert citation_valid(item, name, commit)
                items.append(item)
                fingerprints[chunk.id] = candidate.chunk_fingerprint
        key = (trial['id'], trial['variant'])
        order = [item['chunk_id'] for item in items]
        assert rank_orders.setdefault(key, order) == order, 'rank order changed between repeated trials'
        records.append({**{key: trial[key] for key in ('id', 'variant', 'round', 'order', 'latency_ms')},
                        'items': items})
    scores, timing = {}, {}
    for variant in ('terms-v2', 'lexical-symbol-rrf-v1'):
        scored, first, subsequent = [], [], []
        for case in cases:
            rows = [row for row in records if row['id'] == case['id'] and row['variant'] == variant]
            assert len(rows) == 3
            row = next(row for row in rows if row['round'] == 0)
            case_labels = expected[case['id']]
            scored.append(score_case({'id': case['id'], 'category': case_labels['category'],
                'relevance': case_labels['labels'], 'judgment_complete': False,
                'expected_abstention': None}, row['items'], statistics.median(x['latency_ms'] for x in rows)))
            first.extend(x['latency_ms'] for x in rows if x['round'] == 0)
            subsequent.extend(x['latency_ms'] for x in rows if x['round'] > 0)
        scores[variant] = {'metrics': aggregate(scored), 'cases': scored}
        all_latency = sorted(first + subsequent)
        timing[variant] = {'first_pass_median_ms': statistics.median(first),
                           'subsequent_passes_median_ms': statistics.median(subsequent),
                           'all_trials_median_ms': statistics.median(all_latency),
                           'all_trials_p95_ms': all_latency[math.ceil(len(all_latency) * .95) - 1],
                           'all_trials': len(first) + len(subsequent)}
    implementation = ('app/modules/investigation/query_builder.py', 'app/modules/investigation/retrieval.py',
        'app/modules/investigation/ranking.py', 'app/modules/ingestion/keyword_search.py',
        'app/modules/ingestion/rank_fusion.py', 'app/evaluation/phase3b_symbol.py',
        'app/evaluation/phase3b_fusion.py', 'app/evaluation/phase3c_timing.py',
        'tests/test_phase3c_counterbalanced_pg.py')
    result = {'version': 'phase3c-counterbalanced-development-v1', 'dataset_sha256': frozen['manifest_sha256'],
        'split_sha256': frozen['split_sha256'], 'source_commit': commit, 'source_tree_sha': provenance['source_tree_sha'],
        'implementation_commit': source._git('rev-parse', 'HEAD').decode().strip(),
        'implementation_sha256': {name: hashlib.sha256((root / 'apps/api' / name).read_bytes()).hexdigest()
                                  for name in implementation},
        'database': database, 'snapshot_id': snapshot_id, 'files': len(collection.files),
        'chunks': sum(len(file.chunks) for file in collection.files),
        'repetitions': 3, 'seed': 3103, 'trials': records, 'scores': scores, 'timing': timing,
        'verified_citations': sum(len(row['items']) for row in records),
        'unique_fingerprints': len(fingerprints), 'independent_labels': 0,
        'test_process_peak_rss': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        'test_process_peak_rss_unit': 'bytes' if sys.platform == 'darwin' else 'KiB',
        'semantic_variants': 'BLOCKED: approved real-source inference configuration not available',
        'limitations': ['First pass is not a cold-cache measurement.',
            'Related development cases with incomplete labels; not independent quality.',
            'Direct retrieval only; database resource use and model costs not measured.']}
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write('\n')

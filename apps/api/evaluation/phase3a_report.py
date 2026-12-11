"""Score a verified, locally captured development run; never performs retrieval."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re

from app.evaluation.git_source import GitSource
from app.evaluation.retrieval import citation_valid
from app.modules.investigation.query_builder import build_queries_for_version
from evaluation.fixtures.phase3a_validate_manifest import MANIFEST, validate
from evaluation.phase3a_scoring import aggregate, score_case

REPO = Path(__file__).resolve().parents[3]
IMPLEMENTATION_FILES = ('app/modules/investigation/query_builder.py',
    'app/modules/investigation/retrieval.py', 'app/modules/investigation/ranking.py',
    'app/modules/ingestion/keyword_search.py', 'app/modules/ingestion/code_chunking.py')


def evaluate(raw: bytes) -> dict:
    """Validate the frozen inputs and preserve uncertainty from incomplete labels."""
    frozen = validate()
    dataset = json.loads(MANIFEST.read_bytes())
    capture = json.loads(raw)
    source = dataset['source']
    if (capture.get('version') != 'phase3a-terms-v2-capture-v1'
            or capture.get('dataset_sha256') != dataset['source_fixture']['sha256']
            or capture.get('dataset_split') != 'development'
            or capture.get('source_commit') != source['commit']
            or capture.get('source_tree_sha') != source['tree']
            or capture.get('repository') != source['repository']
            or capture.get('configuration') != {'query_version': 'terms-v2', 'query_limit': 3,
                'per_query_limit': 10, 'evidence_limit': 20, 'statement_timeout_seconds': 3}):
        raise ValueError('capture_provenance_mismatch')
    implementation = capture.get('implementation_commit')
    hashes = capture.get('implementation_sha256')
    if (not isinstance(implementation, str) or not re.fullmatch(r'[0-9a-f]{40}', implementation)
            or not isinstance(hashes, dict) or set(hashes) != set(IMPLEMENTATION_FILES)
            or any(hashes[name] != hashlib.sha256((REPO / 'apps/api' / name).read_bytes()).hexdigest()
                   for name in IMPLEMENTATION_FILES)):
        raise ValueError('capture_implementation_mismatch')
    git_source = GitSource(REPO, source['commit'], source['repository'])
    if (git_source._git('rev-parse', f"{source['commit']}^{{tree}}").decode().strip() != source['tree']
            or git_source._git('rev-parse', '--verify', f'{implementation}^{{commit}}').decode().strip()
            != implementation):
        raise ValueError('capture_git_identity_mismatch')
    if any(hashlib.sha256(git_source._git('show', f'{implementation}:apps/api/{name}')).hexdigest()
           != hashes[name] for name in IMPLEMENTATION_FILES):
        raise ValueError('capture_implementation_commit_mismatch')
    entries = {item['path']: item for item in git_source.entries}
    cached_lines = {}
    rows = capture['cases']
    expected = {case['case_id']: case for case in dataset['cases']}
    if (not isinstance(rows, list) or len(rows) != len(expected)
            or len({item['id'] for item in rows}) != len(expected)
            or {item['id'] for item in rows} != set(expected)):
        raise ValueError('capture_case_set_mismatch')
    scores, citations = [], 0
    for row in rows:
        case = expected[row['id']]
        issue = case['issue']
        queries = build_queries_for_version('terms-v2', issue['title'], issue['description'][:4000], [], 3)
        expected_queries = [{'id': q.id, 'sha256': hashlib.sha256(q.text.encode()).hexdigest()}
                            for q in queries]
        if row['queries'] != expected_queries:
            raise ValueError('capture_query_mismatch')
        items = row['items']
        if (len(items) > 20 or [x['rank'] for x in items] != list(range(1, len(items) + 1))
                or len({x['chunk_id'] for x in items}) != len(items)
                or row['retrieval_status'] != ('ready' if items else 'no_matches' if queries
                                                else 'no_usable_queries')):
            raise ValueError('capture_rank_mismatch')
        for item in items:
            if (item.get('commit_sha') != source['commit'] or item.get('citation_valid') is not True
                    or not citation_valid(item, source['repository'], source['commit'])):
                raise ValueError('capture_citation_mismatch')
            path = item['path']
            entry = entries.get(path)
            if entry is None:
                raise ValueError('capture_source_path_mismatch')
            if path not in cached_lines:
                blob = git_source.blob('', source['repository'], entry['sha'], entry['size'])
                cached_lines[path] = len(blob.decode('utf-8').splitlines())
            if not 1 <= item['start_line'] <= item['end_line'] <= cached_lines[path]:
                raise ValueError('capture_source_range_mismatch')
        citations += len(items)
        adapted = {'id': case['case_id'], 'category': case['category'], 'relevance': case['labels'],
                   'judgment_complete': case['judgment_scope'] == 'complete',
                   'expected_abstention': case['expected_abstention']}
        scores.append(score_case(adapted, items, row['latency_ms'], abstained=None))
    if capture['citation_checks'] != {'valid': citations, 'invalid': 0}:
        raise ValueError('capture_citation_count_mismatch')
    return {'version': 'phase3a-baseline-report-v1', 'dataset_id': dataset['dataset_id'],
            'dataset_manifest_sha256': frozen['manifest_sha256'],
            'splits_sha256': frozen['split_sha256'], 'ranked_capture_sha256': hashlib.sha256(raw).hexdigest(),
            'source': source, 'implementation_commit': capture['implementation_commit'],
            'implementation_sha256': capture['implementation_sha256'],
            'configuration': capture['configuration'], 'snapshot_files': capture['snapshot_files'],
            'snapshot_chunks': capture['snapshot_chunks'], 'label_provenance': capture['label_provenance'],
            'independent_labels': 0, 'heldout_cases': 0, 'excluded_from_recall':
                sum(not case['eligible_for_developer_scoring'] for case in expected.values()),
            'all_returned_citations': {'valid': citations, 'invalid': 0},
            'metrics': aggregate(scores), 'cases': scores,
            'limitations': ['Developer-authored cases previously used to select terms-v2; not independent.',
                'Positive locations are incomplete judgments; unknown chunks are not negative labels.',
                'Abstention requires separately adjudicated expectations and an explicit workflow outcome.',
                'Git citations were verified locally, not opened on GitHub.',
                'The report rechecks Git paths and ranges; database fingerprint assertions rely on the capture.',
                'Latency is direct sequential retrieval only, not end-to-end performance.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    report = evaluate(args.capture.read_bytes())
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write('\n')
    print('Wrote validated development report:', args.output)


if __name__ == '__main__':
    main()

"""Report mechanics use only developer-authored source metadata, not model outputs."""
from copy import deepcopy
import json

import pytest

from app.evaluation.phase3d_report import VARIANTS, make_report, write_private_report
from app.modules.ingestion.citations import github_citation
from app.modules.investigation.retrieval import Candidate


def inputs():
    candidate = Candidate('chunk', 'file', 'sample.py', 'f', 1, 2, 'a' * 64, 'q', 'b' * 64, 1, 0)
    case = {'id': 'case', 'category': 'synthetic', 'relevance': [
        {'path': 'sample.py', 'symbol': 'f', 'start_line': 1, 'end_line': 2, 'grade': 1}],
        'judgment_complete': False}
    trials = [{'id': 'case', 'variant': variant, 'round': number, 'order': index,
               'latency_ms': 1.0 + number, 'items': [candidate]}
              for number in range(2) for index, variant in enumerate(sorted(VARIANTS))]
    commit = 'c' * 40

    def materialize(value):
        return {'chunk_id': value.chunk_id, 'path': value.path, 'symbol': value.symbol,
                'start_line': value.start_line, 'end_line': value.end_line,
                'fingerprint': value.chunk_fingerprint, 'commit_sha': commit,
                'url': github_citation('fixture/repo', commit, value.path, value.start_line, value.end_line),
                'citation_valid': True, 'source_text': 'must never be included'}
    return case, trials, commit, materialize


def test_scores_complete_trials_without_copying_source(tmp_path):
    case, trials, commit, materialize = inputs()
    report = make_report(cases=[case], trials=trials, repository='fixture/repo',
                         commit=commit, materialize=materialize)
    assert set(report['scores']) == VARIANTS
    assert all(row['metrics']['recall']['1'] == 1 for row in report['scores'].values())
    assert all(row['samples'] == 2 and row['median_ms'] == 1.5
               for row in report['direct_retrieval'].values())
    assert 'must never be included' not in json.dumps(report)
    output = write_private_report(tmp_path, 'capture.json', report)
    assert output.stat().st_mode & 0o777 == 0o600
    assert json.loads(output.read_text()) == report
    with pytest.raises(FileExistsError):
        write_private_report(tmp_path, 'capture.json', report)
    with pytest.raises(ValueError, match='phase3d_unsafe_output'):
        write_private_report(tmp_path, '../escape.json', report)


def test_rejects_missing_trials_wrong_ranking_and_unverified_source():
    case, trials, commit, materialize = inputs()
    kwargs = {'cases': [case], 'repository': 'fixture/repo', 'commit': commit, 'materialize': materialize}
    with pytest.raises(ValueError, match='phase3d_incomplete_trials'):
        make_report(trials=trials[:-1], **kwargs)
    changed = deepcopy(trials)
    changed[-1]['items'] = []
    with pytest.raises(ValueError, match='phase3d_nondeterministic_ranking'):
        make_report(trials=changed, **kwargs)
    with pytest.raises(ValueError, match='phase3d_unverified_candidate'):
        make_report(trials=trials, **(kwargs | {'materialize': lambda item: materialize(item) | {
            'citation_valid': False}}))

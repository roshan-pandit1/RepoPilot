"""Synthetic evaluation mechanics; no claims about real model or reviewer quality."""
import pytest
from pydantic import ValidationError

from app.evaluation.investigation_quality import summarize


def observation(**changes):
    return {'run_id': 'run-1', 'case_id': 'case-1', 'provider': 'mock',
            'model': 'fixture/model-v1', 'outcome': 'accepted', **changes}


def review(**changes):
    return {'run_id': 'run-1', 'reviewer_ref': 'reviewer-1', 'origin': 'developer',
            'status': 'submitted', **changes}


def test_unknown_observations_do_not_become_perfect_scores_or_zero_cost():
    result = summarize([observation(citation_total=0, citation_valid=0)], [])['groups'][0]
    assert result['attempts'] == result['accepted'] == 1
    assert result['citation_checks'] == 1 and result['citation_validity'] is None
    assert result['structured_success_rate'] is None
    assert result['latency_ms'] == {'count': 0, 'median': None, 'p95': None}
    assert result['usage']['cost_microusd'] == {'measured_attempts': 0, 'total': None}
    assert result['reviews'] == {}


def test_ratings_are_separated_by_provider_origin_and_adjudication():
    rows = [observation(citation_total=2, citation_valid=1, latency_ms=100.0, input_tokens=23),
            observation(run_id='run-2', provider='local', model='fixture:7b', outcome='provider_error')]
    labels = [review(factual_consistency=2, unsupported_claims=False),
              review(reviewer_ref='reviewer-2', origin='independent_human',
                     status='adjudicated', factual_consistency=1, appropriate_abstention=True)]
    result = {row['provider']: row for row in summarize(rows, labels)['groups']}
    assert result['mock']['citation_validity'] == 0.5
    assert result['mock']['usage']['input_tokens'] == {'measured_attempts': 1, 'total': 23}
    human = result['mock']['reviews']['independent_human:adjudicated']
    assert human['declared_reviewers'] == human['distinct_runs'] == 1
    assert human['metrics']['factual_consistency'] == {'count': 1, 'mean_0_to_2': 1.0}
    assert human['metrics']['unsupported_claims']['fraction_yes'] is None
    assert result['local']['provider_errors'] == 1 and result['local']['reviews'] == {}
    assert 'reviewer-2' not in repr(result)


def test_latency_and_usage_are_based_only_on_measured_attempts():
    rows = [observation(latency_ms=1.0, cost_microusd=0, structured_valid=True),
            observation(run_id='run-2', latency_ms=10.0, structured_valid=False),
            observation(run_id='run-3', outcome='rejected')]
    group = summarize(rows, [])['groups'][0]
    assert group['latency_ms'] == {'count': 2, 'median': 5.5, 'p95': 10.0}
    assert group['usage']['cost_microusd'] == {'measured_attempts': 1, 'total': 0}
    assert group['structured_success_rate'] == 0.5 and group['structured_checks'] == 2
    assert group['rejected'] == 1


@pytest.mark.parametrize('changes', [
    {'citation_total': 1}, {'citation_total': 1, 'citation_valid': 2},
    {'latency_ms': float('nan')}, {'input_tokens': -1}, {'source': 'private text'},
])
def test_invalid_or_source_bearing_observations_are_rejected(changes):
    with pytest.raises(ValidationError):
        summarize([observation(**changes)], [])


def test_duplicate_and_unknown_reviewer_bindings_fail_closed():
    with pytest.raises(ValueError, match='duplicate_run_id'):
        summarize([observation(), observation()], [])
    with pytest.raises(ValueError, match='duplicate_reviewer_run'):
        summarize([observation()], [review(), review()])
    with pytest.raises(ValueError, match='unknown_review_run'):
        summarize([observation()], [review(run_id='foreign')])
    with pytest.raises(ValidationError):
        summarize([observation()], [review(factual_consistency=True)])


def test_empty_evaluation_does_not_invent_independent_results():
    assert summarize([], [])['groups'] == []

import pytest

from app.evaluation.phase3c_timing import measure


def test_counterbalanced_trials_repeat_without_passing_labels_to_candidates():
    seen = []
    def variant(name):
        def run(case):
            assert set(case) == {'id', 'title', 'body'}
            seen.append((name, case['id']))
            return [name, case['id']]
        return run
    cases = [{'id': 'one', 'title': 'first', 'body': '', 'labels': ['secret answer']},
             {'id': 'two', 'title': 'second', 'body': 'detail'}]
    results = measure(cases, {'lexical': variant('lexical'), 'symbol': variant('symbol')},
                      repetitions=4, seed=11)
    assert len(results) == len(seen) == 16
    for case in cases:
        for name in ('lexical', 'symbol'):
            rows = [x for x in results if x['id'] == case['id'] and x['variant'] == name]
            assert len(rows) == 4 and sorted(x['order'] for x in rows) == [0, 0, 1, 1]
            assert all(x['latency_ms'] >= 0 for x in rows)
    again = measure(cases, {'lexical': variant('lexical'), 'symbol': variant('symbol')},
                    repetitions=4, seed=11)
    assert [(x['id'], x['variant'], x['round'], x['order']) for x in results] == [
        (x['id'], x['variant'], x['round'], x['order']) for x in again]


def test_rejects_duplicate_cases_unbounded_repetitions_and_nonlist_results():
    cases = [{'id': 'one', 'title': 'first', 'body': ''}]
    variants = {'a': lambda _: [], 'b': lambda _: []}
    with pytest.raises(ValueError, match='duplicate_counterbalanced_case'):
        measure(cases * 2, variants)
    with pytest.raises(ValueError, match='invalid_counterbalanced_configuration'):
        measure(cases, variants, repetitions=11)
    with pytest.raises(ValueError, match='invalid_counterbalanced_result'):
        measure(cases, {'a': lambda _: (), 'b': lambda _: []})

import math

import pytest

from evaluation.phase3a_scoring import aggregate, score_case


def example():
    return {
        "id": "example", "category": "logic", "judgment_complete": False,
        "expected_abstention": False,
        "relevance": [
            {"path": "a.py", "start_line": 2, "end_line": 3, "grade": 3, "symbol": "f"},
            {"path": "b.py", "start_line": 8, "end_line": 9, "grade": 1, "symbol": "g"},
            {"path": "c.py", "start_line": 1, "end_line": 2, "grade": 0},
        ],
    }


def test_incomplete_judgments_are_reported_and_not_called_negative():
    ranks = [
        {"path": "unknown.py", "start_line": 1, "end_line": 2},
        {"path": "a.py", "start_line": 1, "end_line": 4, "symbol": "f", "citation_valid": True},
        {"path": "c.py", "start_line": 1, "end_line": 2, "citation_valid": True},
        {"path": "a.py", "start_line": 1, "end_line": 4, "symbol": "f", "citation_valid": True},
        {"path": "b.py", "start_line": 7, "end_line": 10, "symbol": "g", "citation_valid": True},
    ]
    row = score_case(example(), ranks, 12.5, abstained=False)
    assert row["recall"] == {"1": 0, "3": .5, "5": 1, "10": 1}
    assert row["judged"] == 3 and row["unjudged"] == 1 and row["duplicate_ranges"] == 1
    assert row["judged_precision_at_5"] == 2 / 3
    assert row["precision_at_5_bounds"] == {"lower": .4, "upper": .6}
    assert row["mrr"] == .5
    assert 0 < row["ndcg_at_10_known_labels"] < 1
    assert row["file_hit_at_10"] and row["symbol_hit_at_10"]
    assert row["citation_counts"] == {"valid": 4, "invalid": 0, "unverified": 1}
    assert row["abstention_correct"] is True


def test_no_positive_labels_and_unobserved_abstention_are_not_scored():
    case = {"id": "insufficient", "relevance": [], "expected_abstention": True}
    row = score_case(case, [], 0)
    assert row["recall"]["10"] is None and row["mrr"] is None
    assert row["judged_precision_at_5"] is None
    assert row["precision_at_5_bounds"] == {"lower": 0, "upper": 0}
    assert row["abstention_correct"] is None
    assert row["citation_counts"] == {"valid": 0, "invalid": 0, "unverified": 0}
    assert score_case(case, [], 0, abstained=False)["abstention_correct"] is False


def test_invalid_citation_cannot_receive_positive_credit():
    rank = [{"path": "a.py", "start_line": 1, "end_line": 4, "symbol": "f", "citation_valid": False}]
    row = score_case(example(), rank, 1)
    assert row["recall"]["10"] == 0 and row["file_hit_at_10"] is False
    assert row["symbol_hit_at_10"] is False
    assert row["citation_counts"]["invalid"] == 1


def test_unverified_citation_does_not_receive_credit_or_become_a_negative():
    rank = [{"path": "a.py", "start_line": 1, "end_line": 4, "symbol": "f"}]
    row = score_case(example(), rank, 1)
    assert row["matched_positive_ranges"] == 0 and row["unjudged"] == 1
    assert row["citation_counts"]["unverified"] == 1
    assert row["precision_at_5_bounds"] == {"lower": 0, "upper": .2}


def test_distinct_chunks_covering_same_positive_are_both_relevant_for_precision():
    case = {"id": "overlap", "relevance": [
        {"path": "a.py", "start_line": 2, "end_line": 3, "grade": 1}]}
    ranks = [{"path": "a.py", "start_line": 1, "end_line": 4, "citation_valid": True},
             {"path": "a.py", "start_line": 2, "end_line": 5, "citation_valid": True}]
    row = score_case(case, ranks, 1)
    assert row["judged"] == 2 and row["duplicate_ranges"] == 0
    assert row["judged_precision_at_5"] == 1
    assert row["precision_at_5_bounds"] == {"lower": .4, "upper": .4}
    assert row["matched_positive_ranges"] == 1 and row["recall"]["10"] == 1
    assert row["ndcg_at_10_known_labels"] == 1


def test_duplicate_unknown_range_is_separate_from_unjudged_unique_ranges():
    rank = {"path": "unknown.py", "start_line": 1, "end_line": 2, "citation_valid": True}
    row = score_case(example(), [rank, rank.copy()], 1)
    assert row["unjudged"] == 1 and row["duplicate_ranges"] == 1
    assert row["precision_at_5_bounds"] == {"lower": 0, "upper": .2}


def test_aggregate_preserves_denominators_and_bootstrap_is_deterministic():
    case = example()
    rows = [score_case({**case, "id": str(i)}, [], float(i)) for i in range(5)]
    report = aggregate(rows)
    assert report["cases"] == report["cases_with_positive_labels"] == 5
    assert report["incomplete_label_cases"] == 5
    assert report["known_positive_ranges"] == 10
    assert report["latency_ms"] == {"median": 2, "p95": 4}
    assert report["per_category"]["logic"]["cases"] == 5
    assert report["recall_at_10_case_bootstrap_95"] == aggregate(rows)["recall_at_10_case_bootstrap_95"]
    assert aggregate(rows[:4])["recall_at_10_case_bootstrap_95"] is None
    assert aggregate([])["latency_ms"] == {"median": None, "p95": None}


@pytest.mark.parametrize("bad_latency", [-1, math.inf, math.nan, True, "1"])
def test_invalid_latency_is_rejected(bad_latency):
    with pytest.raises(ValueError, match="invalid_score_input"):
        score_case(example(), [], bad_latency)


def test_rejects_duplicate_or_malformed_labels_and_items():
    case = example()
    with pytest.raises(ValueError, match="duplicate_relevance_range"):
        score_case({**case, "relevance": [case["relevance"][0]] * 2}, [], 1)
    with pytest.raises(ValueError, match="invalid_relevance_label"):
        score_case({**case, "relevance": [{"path": "a", "start_line": True, "end_line": 2, "grade": 1}]}, [], 1)
    with pytest.raises(ValueError, match="invalid_ranked_item"):
        score_case(case, [{"path": "a", "start_line": 1, "end_line": 2, "citation_valid": 1}], 1)

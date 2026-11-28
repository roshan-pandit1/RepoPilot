"""Metrics for explicitly judged retrieval results; unknown is not irrelevant.

The calling runner is responsible for validating source identities and citations.
This module never fetches source or runs retrieval. Labels are range-level, with
grade 0 for a judged non-relevant range and grades 1--3 for relevant ranges.
"""
from __future__ import annotations

import math
import random
import statistics
from collections import Counter

from app.evaluation.retrieval_heldout import _matches

KS = (1, 3, 5, 10)


def _mean(values):
    present = [x for x in values if x is not None]
    return statistics.mean(present) if present else None


def _percentile(values, fraction):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)] if ordered else None


def _ci(values, *, seed=0, samples=2000):
    """Exploratory case-bootstrap interval; no interval with fewer than 5 cases."""
    values = [x for x in values if x is not None]
    if len(values) < 5:
        return None
    rng = random.Random(seed)
    means = sorted(statistics.mean(rng.choice(values) for _ in values) for _ in range(samples))
    return {"low": means[int(.025 * samples)], "high": means[int(.975 * samples)],
            "samples": samples, "seed": seed, "case_count": len(values)}


def score_case(case: dict, ranked: list[dict], latency_ms: float, *, abstained: bool | None = None) -> dict:
    """Score up to 10 retrieved chunks against positive and explicitly negative labels.

    Recall, MRR and nDCG use only known positive labels (not a claim that labels
    are exhaustive). Precision counts each distinct chunk matching a positive
    label, including overlapping chunks, on judged hits with bounds for the
    unknown returned items. Exact duplicate ranges are separately reported and
    excluded from judged precision; they cannot add a unique-result hit to the
    fixed-five precision bounds. Empty ranks do not add to the upper bound.
    Citation validity must be supplied by the caller as True, False or absent;
    only verified citations receive positive relevance or file/symbol credit.
    Abstention must be an explicit output of the examined workflow; an empty
    ranking is not silently called an abstention.
    """
    if (not isinstance(case, dict) or not isinstance(case.get("id"), str)
            or not isinstance(case.get("relevance"), list) or not isinstance(ranked, list)
            or isinstance(latency_ms, bool) or not isinstance(latency_ms, (float, int))
            or not math.isfinite(latency_ms) or latency_ms < 0
            or abstained is not None and not isinstance(abstained, bool)):
        raise ValueError("invalid_score_input")
    if not isinstance(case.get("judgment_complete", False), bool):
        raise ValueError("invalid_judgment_status")
    labels = case["relevance"]
    identities = set()
    for label in labels:
        if (not isinstance(label, dict) or not isinstance(label.get("path"), str)
                or not label["path"] or any(isinstance(label.get(key), bool)
                or not isinstance(label.get(key), int) for key in ("start_line", "end_line", "grade"))
                or label["start_line"] < 1 or label["end_line"] < label["start_line"]
                or not 0 <= label["grade"] <= 3
                or (label.get("symbol") is not None and not isinstance(label["symbol"], str))):
            raise ValueError("invalid_relevance_label")
        identity = (label["path"], label["start_line"], label["end_line"])
        if identity in identities:
            raise ValueError("duplicate_relevance_range")
        identities.add(identity)
    for item in ranked:
        citation = item.get("citation_valid") if isinstance(item, dict) else None
        if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                or any(isinstance(item.get(key), bool) or not isinstance(item.get(key), int)
                       for key in ("start_line", "end_line"))
                or item["start_line"] < 1 or item["end_line"] < item["start_line"]
                or (citation is not None and not isinstance(citation, bool))
                or (item.get("symbol") is not None and not isinstance(item["symbol"], str))):
            raise ValueError("invalid_ranked_item")
    expected = case.get("expected_abstention")
    if expected is not None and not isinstance(expected, bool):
        raise ValueError("invalid_expected_abstention")

    relevant = {i for i, label in enumerate(labels) if label["grade"] > 0}
    matched: set[int] = set()
    seen: set[tuple] = set()
    gains, is_judged, is_unknown, positive_hits, matched_counts = [], [], [], [], []
    duplicates = 0
    for item in ranked[:10]:
        identity = (item.get("path"), item.get("start_line"), item.get("end_line"))
        # Neither invalid nor unverified citations may receive relevance credit.
        hits = ([i for i, label in enumerate(labels) if _matches(item, label)]
                if item.get("citation_valid") is True else [])
        new = [i for i in hits if i in relevant and i not in matched]
        duplicate = identity in seen
        seen.add(identity)
        duplicates += duplicate
        gain = max((labels[i]["grade"] for i in new), default=0) if not duplicate else 0
        count = len(new) if not duplicate else 0
        if not duplicate:
            matched.update(new)
        gains.append(gain)
        is_judged.append(bool(hits) and not duplicate)
        is_unknown.append(not hits and not duplicate)
        positive_hits.append(any(i in relevant for i in hits) and not duplicate)
        matched_counts.append(count)

    recalls = {str(k): sum(matched_counts[:k]) / len(relevant) if relevant else None for k in KS}
    # Rank slots without an item are not unknown documents, hence cannot be positive.
    judged5 = sum(is_judged[:5])
    correct5 = sum(positive_hits[:5])
    unknown5 = sum(is_unknown[:5])
    first = next((rank for rank, gain in enumerate(gains, 1) if gain), None)
    ideal_grades = sorted((labels[i]["grade"] for i in relevant), reverse=True)[:10]
    ideal = sum((2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(ideal_grades, 1))
    dcg = sum((2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(gains, 1))
    paths = {labels[i]["path"] for i in relevant}
    symbols = {(labels[i]["path"], labels[i].get("symbol")) for i in relevant if labels[i].get("symbol")}
    eligible = [item for item in ranked[:10] if item.get("citation_valid") is True]
    file_hit = any(item.get("path") in paths for item in eligible) if paths else None
    symbol_hit = (any((item.get("path"), item.get("symbol")) in symbols for item in eligible)
                  if symbols else None)
    citation = Counter("valid" if item.get("citation_valid") is True else
                       "invalid" if item.get("citation_valid") is False else "unverified"
                       for item in ranked[:10])
    return {
        "id": case["id"], "category": case.get("category", "unspecified"),
        "judgment_complete": case.get("judgment_complete", False),
        "known_positive_ranges": len(relevant), "matched_positive_ranges": len(matched),
        "returned": len(gains), "judged": sum(is_judged), "unjudged": sum(is_unknown),
        "duplicate_ranges": duplicates,
        "recall": recalls, "judged_precision_at_5": correct5 / judged5 if judged5 else None,
        "precision_at_5_bounds": {"lower": correct5 / 5, "upper": (correct5 + unknown5) / 5},
        "mrr": (1 / first if first else 0) if relevant else None,
        "ndcg_at_10_known_labels": dcg / ideal if ideal else None,
        "file_hit_at_10": file_hit, "symbol_hit_at_10": symbol_hit,
        "evidence_coverage": len(matched) / len(relevant) if relevant else None,
        "citation_counts": {key: citation[key] for key in ("valid", "invalid", "unverified")},
        "expected_abstention": expected, "actual_abstention": abstained,
        "abstention_correct": expected == abstained if expected is not None and abstained is not None else None,
        "latency_ms": float(latency_ms),
    }


def aggregate(rows: list[dict]) -> dict:
    """Aggregate case-level metrics and preserve denominators and unknown labels."""
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("invalid_rows")
    recalls = {str(k): _mean(row["recall"][str(k)] for row in rows) for k in KS}
    latencies = [row["latency_ms"] for row in rows]
    citations = {key: sum(row["citation_counts"][key] for row in rows)
                 for key in ("valid", "invalid", "unverified")}
    abstention_cases = [row for row in rows if row["abstention_correct"] is not None]
    results = {"cases": len(rows), "cases_with_positive_labels": sum(row["known_positive_ranges"] > 0 for row in rows),
        "incomplete_label_cases": sum(not row["judgment_complete"] for row in rows),
        "known_positive_ranges": sum(row["known_positive_ranges"] for row in rows),
        "matched_positive_ranges": sum(row["matched_positive_ranges"] for row in rows),
        "returned": sum(row["returned"] for row in rows), "judged": sum(row["judged"] for row in rows),
        "unjudged": sum(row["unjudged"] for row in rows),
        "duplicate_ranges": sum(row["duplicate_ranges"] for row in rows), "recall": recalls,
        "judged_precision_at_5": _mean(row["judged_precision_at_5"] for row in rows),
        "precision_at_5_bounds": {edge: _mean(row["precision_at_5_bounds"][edge] for row in rows)
                                  for edge in ("lower", "upper")},
        "mrr": _mean(row["mrr"] for row in rows),
        "ndcg_at_10_known_labels": _mean(row["ndcg_at_10_known_labels"] for row in rows),
        "file_hit_at_10": _mean(row["file_hit_at_10"] for row in rows),
        "symbol_hit_at_10": _mean(row["symbol_hit_at_10"] for row in rows),
        "evidence_coverage": _mean(row["evidence_coverage"] for row in rows),
        "citation_counts": citations,
        "abstention": {"evaluated": len(abstention_cases),
                       "correct": sum(row["abstention_correct"] for row in abstention_cases)},
        "latency_ms": {"median": statistics.median(latencies) if latencies else None,
                       "p95": _percentile(latencies, .95)},
        "recall_at_10_case_bootstrap_95": _ci([row["recall"]["10"] for row in rows])}
    results["per_category"] = {category: {"cases": len(group),
        "recall_at_10": _mean(row["recall"]["10"] for row in group),
        "unjudged": sum(row["unjudged"] for row in group)}
        for category in sorted({row["category"] for row in rows})
        if (group := [row for row in rows if row["category"] == category])}
    results["limitations"] = ("Unjudged results are unknown. Known-label recall and nDCG do not establish "
                              "complete ground truth; judged precision and bounds are not full precision. "
                              "Case bootstrap assumes exchangeable cases and may be misleading for related cases.")
    return results

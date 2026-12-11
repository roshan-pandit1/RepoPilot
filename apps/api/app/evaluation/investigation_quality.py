"""Aggregate report-evaluation observations without source text or model execution.

The caller supplies deterministic validation results and reviewer assessments.
This module cannot verify the assessments, reviewers' independence, or whether a
provider actually ran. Unassessed questions are omitted from their denominators.
"""
from collections import defaultdict
from math import ceil
from statistics import median
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_ID = r'^[A-Za-z0-9_.:-]{1,100}$'
_RATING_FIELDS = ('factual_consistency', 'hypothesis_relevance', 'diagnostic_usefulness',
                  'debugging_actionability', 'missing_information')
_BOOLEAN_FIELDS = ('unsupported_claims', 'appropriate_abstention')


class ReportObservation(BaseModel):
    """A source-free result from one report attempt; unknown measurements are null."""
    model_config = ConfigDict(extra='forbid', strict=True)
    run_id: str = Field(pattern=_ID)
    case_id: str = Field(pattern=_ID)
    provider: str = Field(pattern=_ID)
    model: str = Field(pattern=r'^[A-Za-z0-9_.:/-]{1,120}$')
    outcome: Literal['accepted', 'rejected', 'provider_error']
    structured_valid: bool | None = None
    citation_total: int | None = Field(default=None, ge=0)
    citation_valid: int | None = Field(default=None, ge=0)
    latency_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cost_microusd: int | None = Field(default=None, ge=0)

    @model_validator(mode='after')
    def valid_citation_counts(self):
        if (self.citation_total is None) != (self.citation_valid is None):
            raise ValueError('citation counts must both be supplied or both be unknown')
        if self.citation_total is not None and self.citation_valid > self.citation_total:
            raise ValueError('valid citations cannot exceed total citations')
        return self


class ReviewJudgment(BaseModel):
    """A single identified review; independence is a declaration, not a proof."""
    model_config = ConfigDict(extra='forbid', strict=True)
    run_id: str = Field(pattern=_ID)
    reviewer_ref: str = Field(pattern=_ID)
    origin: Literal['developer', 'independent_human', 'model_assisted']
    status: Literal['submitted', 'adjudicated']
    factual_consistency: int | None = Field(default=None, ge=0, le=2)
    hypothesis_relevance: int | None = Field(default=None, ge=0, le=2)
    diagnostic_usefulness: int | None = Field(default=None, ge=0, le=2)
    debugging_actionability: int | None = Field(default=None, ge=0, le=2)
    missing_information: int | None = Field(default=None, ge=0, le=2)
    unsupported_claims: bool | None = None
    appropriate_abstention: bool | None = None


def _distribution(values):
    if not values:
        return {'count': 0, 'median': None, 'p95': None}
    values = sorted(values)
    return {'count': len(values), 'median': median(values), 'p95': values[ceil(len(values) * .95) - 1]}


def summarize(observations: list[dict], judgments: list[dict]) -> dict:
    """Group by provider/model and declared judgment origin/status; never infer missing data.

    Ratings are 0–2 reviewer scores; means are per submitted rating, not per
    independently adjudicated case. Origin is supplied by the caller. A zero
    citation denominator yields null, not a perfect citation-validity score.
    """
    rows = [ReportObservation.model_validate(row) for row in observations]
    reviews = [ReviewJudgment.model_validate(row) for row in judgments]
    by_run = {row.run_id: row for row in rows}
    if len(by_run) != len(rows):
        raise ValueError('duplicate_run_id')
    review_keys = [(review.run_id, review.reviewer_ref) for review in reviews]
    if len(set(review_keys)) != len(reviews):
        raise ValueError('duplicate_reviewer_run')
    if any(review.run_id not in by_run for review in reviews):
        raise ValueError('unknown_review_run')

    groups = defaultdict(list)
    for row in rows:
        groups[(row.provider, row.model)].append(row)
    output = []
    for (provider, model), group in sorted(groups.items()):
        ids = {row.run_id for row in group}
        citation_rows = [row for row in group if row.citation_total is not None]
        structured_rows = [row for row in group if row.structured_valid is not None]
        citation_total = sum(row.citation_total for row in citation_rows)
        citation_valid = sum(row.citation_valid for row in citation_rows)
        entry = {'provider': provider, 'model': model, 'attempts': len(group),
                 'accepted': sum(row.outcome == 'accepted' for row in group),
                 'rejected': sum(row.outcome == 'rejected' for row in group),
                 'provider_errors': sum(row.outcome == 'provider_error' for row in group),
                 'structured_checks': len(structured_rows),
                 'structured_valid': sum(row.structured_valid for row in structured_rows),
                 'structured_success_rate': (sum(row.structured_valid for row in structured_rows)
                                             / len(structured_rows) if structured_rows else None),
                 'citation_checks': len(citation_rows), 'citations_total': citation_total,
                 'citations_valid': citation_valid,
                 'citation_validity': citation_valid / citation_total if citation_total else None,
                 'latency_ms': _distribution([row.latency_ms for row in group if row.latency_ms is not None]),
                 'usage': {key: {'measured_attempts': sum(getattr(row, key) is not None for row in group),
                                 'total': sum(getattr(row, key) for row in group if getattr(row, key) is not None)
                                 if any(getattr(row, key) is not None for row in group) else None}
                           for key in ('input_tokens', 'output_tokens', 'cost_microusd')},
                 'reviews': {}}
        grouped_reviews = defaultdict(list)
        for review in reviews:
            if review.run_id in ids:
                grouped_reviews[(review.origin, review.status)].append(review)
        for (origin, status), items in sorted(grouped_reviews.items()):
            metrics = {}
            for name in _RATING_FIELDS:
                scored = [getattr(item, name) for item in items if getattr(item, name) is not None]
                metrics[name] = {'count': len(scored), 'mean_0_to_2': sum(scored) / len(scored) if scored else None}
            for name in _BOOLEAN_FIELDS:
                scored = [getattr(item, name) for item in items if getattr(item, name) is not None]
                metrics[name] = {'count': len(scored), 'yes': sum(scored),
                                 'fraction_yes': sum(scored) / len(scored) if scored else None}
            entry['reviews'][origin + ':' + status] = {
                'judgments': len(items), 'distinct_runs': len({item.run_id for item in items}),
                'declared_reviewers': len({item.reviewer_ref for item in items}), 'metrics': metrics}
        output.append(entry)
    return {'version': 'investigation-quality-v1', 'groups': output,
            'limitations': ['Caller supplies validation outcomes and reviewer origin; they are not independently verified.',
                            'Ratings are per judgment, not a measured independent-accuracy estimate.',
                            'Citation validity does not prove a hypothesis is correct.']}

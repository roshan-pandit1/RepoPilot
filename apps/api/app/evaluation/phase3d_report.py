"""Score and preserve already-produced five-variant trials; never run inference.

The caller must independently establish source, embedding and model provenance.
The supplied materializer must verify each result against the pinned source and
snapshot; this module checks the resulting identity and citation but cannot
attest that source verification or model execution actually occurred.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import statistics

from app.evaluation.retrieval import citation_valid
from app.modules.investigation.retrieval import Candidate
from evaluation.phase3a_scoring import aggregate, score_case

VARIANTS = frozenset({'terms-v2', 'lexical-symbol-rrf-v1', 'p3c-semantic-v1',
                      'p3c-lex-sem-rrf-v1', 'p3c-lex-sym-sem-rrf-v1'})


def _timing(values):
    ordered = sorted(values)
    return {'median_ms': statistics.median(ordered),
            'p95_ms': ordered[max(0, math.ceil(.95 * len(ordered)) - 1)],
            'samples': len(ordered)}


def make_report(*, cases, trials, repository, commit, materialize):
    """Validate and score complete paired trials with the existing known-label scorer.

    Case dicts are frozen scoring inputs, never search inputs. The required
    materializer must verify the candidate against its source snapshot and return
    metadata only, including a `citation_valid` boolean. Empty lists are not
    inferred to mean abstention. Direct retrieval timings include application and
    fusion work and must not be represented as database-only or end-to-end time.
    """
    if (not isinstance(cases, list) or not cases or not isinstance(trials, list)
            or not isinstance(repository, str) or not isinstance(commit, str)
            or not callable(materialize)):
        raise ValueError('phase3d_invalid_report')
    labels = {case['id']: case for case in cases}
    if len(labels) != len(cases) or not labels:
        raise ValueError('phase3d_duplicate_case')
    seen, results = set(), []
    for trial in trials:
        case_id, variant, round_number = trial['id'], trial['variant'], trial['round']
        key = (case_id, variant, round_number)
        elapsed = trial['latency_ms']
        if (case_id not in labels or variant not in VARIANTS or type(round_number) is not int
                or round_number < 0 or key in seen or type(trial['order']) is not int
                or not 0 <= trial['order'] < len(VARIANTS) or isinstance(elapsed, bool)
                or not isinstance(elapsed, (int, float)) or not math.isfinite(elapsed)
                or elapsed < 0 or not isinstance(trial['items'], list) or len(trial['items']) > 20):
            raise ValueError('phase3d_invalid_trial')
        seen.add(key)
        items = []
        for rank, candidate in enumerate(trial['items'], 1):
            if not isinstance(candidate, Candidate):
                raise ValueError('phase3d_invalid_candidate')
            item = materialize(candidate)
            if (not isinstance(item, dict) or item.get('citation_valid') is not True
                    or (item.get('chunk_id'), item.get('path'), item.get('symbol'),
                        item.get('start_line'), item.get('end_line'), item.get('fingerprint'))
                    != (candidate.chunk_id, candidate.path, candidate.symbol, candidate.start_line,
                        candidate.end_line, candidate.chunk_fingerprint)
                    or not citation_valid(item, repository, commit)):
                raise ValueError('phase3d_unverified_candidate')
            # Avoid copying arbitrary materializer fields such as source text.
            items.append({name: item[name] for name in ('chunk_id', 'path', 'symbol', 'start_line',
                         'end_line', 'fingerprint', 'commit_sha', 'url', 'citation_valid')} | {'rank': rank})
        results.append({'id': case_id, 'variant': variant, 'round': round_number,
                        'order': trial['order'], 'latency_ms': float(elapsed), 'items': items})
    rounds = {row['round'] for row in results}
    if (not rounds or rounds != set(range(len(rounds)))
            or len(seen) != len(labels) * len(VARIANTS) * len(rounds)
            or any((case, variant, number) not in seen for case in labels
                   for variant in VARIANTS for number in rounds)):
        raise ValueError('phase3d_incomplete_trials')
    for case in labels:
        for number in rounds:
            positions = [row['order'] for row in results if row['id'] == case and row['round'] == number]
            if sorted(positions) != list(range(len(VARIANTS))):
                raise ValueError('phase3d_invalid_trial_order')
    scores, timings = {}, {}
    for variant in sorted(VARIANTS):
        selected = [row for row in results if row['variant'] == variant]
        scored = []
        for case_id, case in labels.items():
            group = sorted((row for row in selected if row['id'] == case_id), key=lambda row: row['round'])
            first_order = [item['chunk_id'] for item in group[0]['items']]
            if any([item['chunk_id'] for item in row['items']] != first_order for row in group[1:]):
                raise ValueError('phase3d_nondeterministic_ranking')
            scored.append(score_case(case, group[0]['items'], statistics.median(row['latency_ms'] for row in group)))
        scores[variant] = {'metrics': aggregate(scored), 'cases': scored}
        timings[variant] = _timing([row['latency_ms'] for row in selected])
    return {'version': 'phase3d-development-comparison-v1', 'repository': repository,
            'source_commit': commit, 'trials': results, 'scores': scores, 'direct_retrieval': timings,
            'limitations': ['In-sample incomplete labels; not independent accuracy.',
                            'Direct retrieval excludes embedding and includes application and fusion work.',
                            'Source verification and model provenance are the caller’s responsibility.']}


def write_private_report(directory: Path, name: str, report: dict):
    """Write a new metadata-only JSON file in a pre-existing owner-only directory."""
    directory = Path(directory)
    if (not directory.is_absolute() or directory.is_symlink() or not directory.is_dir()
            or directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077
            or not isinstance(name, str) or name in {'', '.', '..'} or Path(name).name != name
            or not name.endswith('.json')):
        raise ValueError('phase3d_unsafe_output')
    target = directory / name
    data = (json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()
    if len(data) > 25_000_000:
        raise ValueError('phase3d_output_too_large')
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
    return target

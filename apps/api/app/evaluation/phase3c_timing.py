"""Counterbalanced, bounded timing for explicitly supplied experimental retrieval functions.

This does not load a model or construct judgments. All functions receive only
the case ID and issue text, never relevance labels or expected source paths.
"""
from __future__ import annotations

import math
import random
from time import perf_counter


def measure(cases, variants, *, repetitions=3, seed=3103, clock=perf_counter):
    """Return paired trial results; first pass is not claimed as a cold-cache run."""
    if (not isinstance(cases, list) or not 1 <= len(cases) <= 100
            or not isinstance(variants, dict) or not 2 <= len(variants) <= 8
            or type(repetitions) is not int or not 1 <= repetitions <= 10
            or type(seed) is not int or not callable(clock)
            or any(not isinstance(name, str) or not name or not callable(fn)
                   for name, fn in variants.items())):
        raise ValueError('invalid_counterbalanced_configuration')
    safe = []
    for case in cases:
        if (not isinstance(case, dict) or not isinstance(case.get('id'), str)
                or not case['id'] or not isinstance(case.get('title'), str)
                or not isinstance(case.get('body'), str)):
            raise ValueError('invalid_counterbalanced_case')
        safe.append({'id': case['id'], 'title': case['title'], 'body': case['body']})
    if len({case['id'] for case in safe}) != len(safe):
        raise ValueError('duplicate_counterbalanced_case')
    names = list(variants)
    randomizer = random.Random(seed)
    results = []
    for round_number in range(repetitions):
        positions = list(range(len(safe)))
        randomizer.shuffle(positions)
        for index in positions:
            # Rotations counterbalance invocation order without tuning from outcomes.
            shift = (index + round_number) % len(names)
            order = names[shift:] + names[:shift]
            for position, name in enumerate(order):
                start = clock()
                ranked = variants[name](dict(safe[index]))
                elapsed = (clock() - start) * 1000
                if not isinstance(ranked, list) or not math.isfinite(elapsed) or elapsed < 0:
                    raise ValueError('invalid_counterbalanced_result')
                results.append({'id': safe[index]['id'], 'variant': name, 'round': round_number,
                                'order': position, 'latency_ms': elapsed, 'items': ranked})
    return results

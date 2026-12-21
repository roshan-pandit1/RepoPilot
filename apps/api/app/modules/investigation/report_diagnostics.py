"""Opt-in, task-local diagnostics. Never accept response bodies, input or exception messages."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum


class Rejection(str, Enum):
    JSON = 'invalid_json'
    SHAPE = 'invalid_shape'
    REFERENCE = 'invalid_reference_format'
    TEXT = 'invalid_text_length'
    EMPTY = 'empty_text'
    COUNT = 'too_many_items'
    ENCODING = 'invalid_encoding'


@dataclass(slots=True)
class Metrics:
    transport_ns: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    rejection: Rejection | None = None


_active: ContextVar[Metrics | None] = ContextVar('report_metrics', default=None)


@contextmanager
def capture_report_metrics():
    metrics = Metrics()
    token = _active.set(metrics)
    try:
        yield metrics
    finally:
        _active.reset(token)


def note_transport(duration_ns):
    metrics = _active.get()
    if metrics is not None and type(duration_ns) is int and duration_ns >= 0:
        metrics.transport_ns = duration_ns


def note_completion(inputs, outputs, reasoning):
    metrics = _active.get()
    if (metrics is not None and type(inputs) is type(outputs) is int
            and 0 < inputs <= 4096 and 0 < outputs <= 1024
            and (reasoning is None or type(reasoning) is int and 0 <= reasoning <= outputs)):
        metrics.input_tokens = inputs
        metrics.output_tokens = outputs
        metrics.reasoning_tokens = reasoning


def note_rejection(reason):
    metrics = _active.get()
    if metrics is not None and type(reason) is Rejection and metrics.rejection is None:
        metrics.rejection = reason

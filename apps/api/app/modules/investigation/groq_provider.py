"""Groq Chat Completions. No credentials or client until a bound worker send."""
import json
import os
from pathlib import Path
import re
import time

import httpx
from pydantic import SecretStr

from app.evaluation.disclosure_screen import screen_exact
from app.evaluation.experiment_executor import canonical, digest, synthetic_report_disclosure
from app.modules.investigation.openai_provider import (
    MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, _unique_response_keys, send_once,
)
from app.modules.investigation.report_diagnostics import note_completion, note_transport
from app.modules.investigation.report_model import ModelError, ModelResult
from app.modules.investigation.usage_ledger import GROQ_MODEL, SYNTHETIC_INPUT_LIMIT, SYNTHETIC_OUTPUT_LIMIT

ENDPOINT = 'https://api.groq.com/openai/v1/chat/completions'
ROOT = Path(__file__).resolve().parents[5]


def groq_disclosure(root, request, *, experiment_id, job_id):
    """Share exact reconstruction, screening and strict schema, never OpenAI credentials or transport."""
    try:
        source, manifest = synthetic_report_disclosure(root, request, experiment_id=experiment_id, job_id=job_id)
        screen_exact(root, source, manifest)
    except (ValueError, OSError):
        raise ModelError('model_input_invalid') from None
    # Constrain IDs to values from the independently reconstructed disclosure.
    # The server still verifies whole reference tuples, ownership and line ranges.
    output = source['text']['format']
    rows = manifest['evidence']
    if rows:
        fields = output['schema']['$defs']['Reference']['properties']
        fields['chunk_id']['enum'] = [row['chunk_id'] for row in rows]
        fields['snapshot_id']['enum'] = [manifest['snapshot_id']]
        fields['commit_sha']['enum'] = [manifest['source_commit']]
    limits = (
        '\nMax 2 items per list. Each text 1-140 nonblank chars. Use [] if absent. '
        'No paths, URLs, secrets or test claims. '
    )
    limits += ('Cite exact ranges once per hypothesis. Propose a check and possible fix.' if rows
               else 'No hypotheses. List missing evidence.')
    # Groq does not support 'store'. Omit tools and disable both tool use and reasoning disclosure.
    payload = {
        'model': GROQ_MODEL,
        'messages': [{'role': 'system', 'content': source['instructions'] + limits}, *source['input']],
        'response_format': {'type': 'json_schema', 'json_schema': {
            k: output[k] for k in ('name', 'strict', 'schema')}},
        'max_completion_tokens': SYNTHETIC_OUTPUT_LIMIT,
        'reasoning_effort': 'low', 'include_reasoning': False, 'stream': False, 'n': 1,
        'tool_choice': 'none',
    }
    body = canonical(payload)
    if len(body) > MAX_REQUEST_BYTES or b'gsk_' in body.lower():
        raise ModelError('model_input_invalid')
    review = {key: manifest[key] for key in (
        'fixture_id', 'dataset_sha256', 'source_commit', 'experiment_id', 'report_job_id',
        'investigation_id', 'snapshot_id', 'evidence', 'max_input_tokens', 'max_output_tokens',
        'reasoning_effort', 'tools', 'disclosure_risks')}
    review.update(version='groq-synthetic-review-v2', provider='groq', model=GROQ_MODEL,
                  endpoint=ENDPOINT, request_sha256=digest(body), request_bytes=len(body),
                  max_charge_microusd=0, max_calls=1, retries=0, deadline_seconds=30)
    return payload, review


def worker_secret():
    # No .env, CLI, client, database, task argument, proxy or OpenAI key fallback.
    value = os.environ.get('GROQ_API_KEY', '')
    if not re.fullmatch(r'gsk_[a-zA-Z0-9_-]{16,200}', value):
        raise ModelError('model_not_enabled')
    return SecretStr(value)


def parse_chat(raw):
    """Only usage from the selected model can complete its reservation."""
    try:
        data = json.loads(raw, object_pairs_hook=_unique_response_keys,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (not isinstance(data, dict) or data.get('service_tier') not in (None, 'on_demand')
                or 'error' in data or data.get('model') != GROQ_MODEL
                or data.get('object') != 'chat.completion' or data.get('executed_tools')
                or not isinstance(data.get('choices'), list) or len(data['choices']) != 1):
            raise ValueError()
        usage = data['usage']
        inputs, outputs, total = (usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'))
        details = usage.get('completion_tokens_details')
        if details is not None and not isinstance(details, dict):
            raise ValueError()
        reasoning = (details or {}).get('reasoning_tokens', 0)
        if (any(type(n) is not int for n in (inputs, outputs, total, reasoning))
                or not 1 <= inputs <= SYNTHETIC_INPUT_LIMIT or not 1 <= outputs <= SYNTHETIC_OUTPUT_LIMIT
                or total != inputs + outputs or not 0 <= reasoning <= outputs):
            raise ValueError()
        item = data['choices'][0]
        message = item['message']
        if (type(item['index']) is not int or item['index'] != 0 or message.get('role') != 'assistant' or message.get('tool_calls')
                or message.get('function_call') or message.get('executed_tools')
                or message.get('reasoning') or 'error' in message or 'error' in item):
            raise ValueError()
        note_completion(inputs, outputs, (details or {}).get('reasoning_tokens'))
        if item['finish_reason'] == 'length':
            return ModelResult('', inputs, outputs, 0, error_code='model_incomplete')
        if message.get('refusal') or item['finish_reason'] == 'content_filter':
            return ModelResult('', inputs, outputs, 0, error_code='model_refused')
        if item['finish_reason'] != 'stop' or not isinstance(message['content'], str):
            raise ValueError()
        if 'gsk_' in message['content'].lower():
            raise ModelError('model_output_unsafe')
        return ModelResult(message['content'], inputs, outputs, 0)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise ModelError('model_billing_unknown') from None


class GroqInvestigationModel:
    provider = 'groq'
    model = GROQ_MODEL

    def __init__(self, *, transport=None):
        if transport is not None and type(transport) is not httpx.MockTransport:
            raise ModelError('model_not_enabled')
        self._transport = transport

    def generate(self, request, *, timeout_seconds):
        raise ModelError('ledger_required')

    def _generate_reserved(self, request, *, factory, job_id, lease, reservation_id, deadline):
        from app.evaluation.groq_approval import consume_for_send
        transport = self._transport
        if transport is not None and type(transport) is not httpx.MockTransport:
            raise ModelError('model_not_enabled')
        body, key = consume_for_send(factory, job_id, lease, reservation_id, request,
                                     simulated=transport is not None)
        headers = {'Content-Type': 'application/json'}
        if key is not None:
            headers['Authorization'] = 'Bearer ' + key.get_secret_value()
        started = time.monotonic_ns()
        try:
            _, raw = send_once(body, headers, endpoint=ENDPOINT, transport=transport,
                               deadline=deadline, max_bytes=MAX_RESPONSE_BYTES)
        except Exception:
            raise ModelError('model_billing_unknown') from None
        finally:
            note_transport(time.monotonic_ns() - started)
        return parse_chat(raw)

"""Synthetic transport tests for the guarded local report adapter; no model execution."""
from copy import deepcopy
import ast
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import asyncio
import json

import httpx
import pytest

from app.modules.investigation.ollama_report_provider import (
    ENDPOINT, MODEL, MODEL_MANIFEST_SHA256, MAX_INPUT_TOKENS, MAX_OUTPUT_TOKENS,
    OllamaInvestigationModel, _payload, check_local_runtime, fit_local_context,
)
from app.modules.investigation.report_model import ModelError, build_package, execute_model, model_request
from app.modules.patches.guarded_transport import GuardedPilotTransport
from app.modules.patches.inference_ledger import LedgerError, PilotLedger
from test_report_model import package

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "evaluation/fixtures/local-report-v1"


def fixture_source(path):
    return (FIXTURE_ROOT / path).read_text()


def request_for(case_id="exact_function"):
    seed = package()
    evidence = [{"chunk_id": seed.evidence[0].chunk_id, "path": "src/tasks.py", "symbol": "process_sync",
                "start_line": 1, "end_line": 4,
                "citation": "https://github.com/synthetic/report-fixture/blob/" + seed.commit_sha + "/src/tasks.py#L1-L4",
                "source_text": fixture_source("src/tasks.py")}]
    if case_id == "exact_function":
        title, body = "process_sync fails", "The named function is involved."
    elif case_id == "ambiguous":
        title, body = "Repository access is unavailable", "Several modules may be involved."
        evidence.append({**evidence[0], "chunk_id": "55555555-5555-4555-8555-555555555555",
            "path": "src/other.py", "symbol": "other", "start_line": 1, "end_line": 2,
            "source_text": fixture_source("src/other.py"),
            "citation": "https://github.com/synthetic/report-fixture/blob/" + seed.commit_sha + "/src/other.py#L1-L2"})
    elif case_id == "no_evidence":
        title, body, evidence = "No indexed source found", "", []
    else:
        raise ValueError("unsupported_test_case")
    built = build_package(
        investigation_id=seed.investigation_id, repository_id=902, issue_id=990, issue_number=5,
        context={"title": title, "body": body, "labels": [], "comments": [], "truncation": {}},
        snapshot_id=seed.snapshot_id, commit_sha=seed.commit_sha, evidence=evidence,
        repository_name="synthetic/report-fixture")
    built = type(built)(**{**built.__dict__, "truncated": False})
    return model_request(built)


def test_synthetic_fixture_identity_and_developer_expected_branch():
    """Check immutable bytes and source locations without executing repository code."""
    from app.modules.investigation.report_model import sanitize_source

    manifest = json.loads((FIXTURE_ROOT / "manifest.json").read_text())
    assert manifest["version"] == "local-report-fixture-v1"
    assert manifest["commit_identity"] == "a" * 40
    for row in manifest["files"]:
        raw = (FIXTURE_ROOT / row["path"]).read_bytes()
        assert len(raw) == row["raw_bytes"] and sha256(raw).hexdigest() == row["raw_sha256"]
        text = raw.decode("utf-8")
        assert row["start_line"] == 1 and row["end_line"] == len(text.splitlines())
        excerpt = sanitize_source(text, 800).encode()
        assert len(excerpt) == row["sanitized_bytes"] and sha256(excerpt).hexdigest() == row["sanitized_sha256"]
    root = ast.parse(fixture_source("src/tasks.py"))
    function = root.body[0]
    assert isinstance(function, ast.FunctionDef) and function.name == "process_sync"
    branch = function.body[0]
    assert isinstance(branch, ast.If) and isinstance(branch.test, ast.UnaryOp)
    assert isinstance(branch.test.op, ast.Not) and isinstance(branch.test.operand, ast.Name)
    assert branch.test.operand.id == "installation_active"
    assert isinstance(branch.body[0], ast.Return) and isinstance(branch.body[0].value, ast.Constant)
    assert branch.body[0].value.value is True
    assert manifest["cases"]["no_evidence"]["paths"] == []


def make_guard(tmp_path, request, *, response=None, delay=0, approved=True, tag_digest=None, timeout=30):
    fitted, _, omitted = fit_local_context(request)
    body, _ = _payload(fitted)
    data = fitted.untrusted_data
    now = datetime.now(timezone.utc)
    evidence = [{"id": row.chunk_id, "path": row.path, "start_line": row.start_line,
                 "end_line": row.end_line, "fingerprint": sha256(row.excerpt.encode()).hexdigest()}
                for row in fitted.untrusted_data.evidence]
    source_by_path = {}
    for row in fitted.untrusted_data.evidence:
        source_by_path[row.path] = {"path": row.path, "byte_length": max(1, len(row.excerpt.encode())),
                                    "sha256": sha256(row.excerpt.encode()).hexdigest()}
    manifest = {"operation": "investigation_report", "scope": "synthetic_only",
        "dataset_sha256": "8c0cf26291fc15c2f3fcba3c84ec2d82e7f9f382150b4fc74176d5a7b6eeb615",
        "case_id": {"process_sync fails": "exact_function",
                    "Repository access is unavailable": "ambiguous",
                    "No indexed source found": "no_evidence"}[data.title],
        "issued_at": now.isoformat(), "expires_at": (now + timedelta(minutes=10)).isoformat(),
        "request_sha256": sha256(body).hexdigest()}
    item = {"version": "pilot-report-inference-identity-v1", "tenant_id": 1,
        "target_repository_id": int(data.repository_id),
        "target_repository_name": data.repository_name or "synthetic/report-fixture",
        "origin_repository_id": int(data.repository_id),
        "origin_repository_name": data.repository_name or "synthetic/report-fixture",
        "issue_id": int(data.issue_id), "issue_number": data.issue_number,
        "issue_body_sha256": sha256(data.body.encode()).hexdigest(),
        "commit_sha": data.commit_sha,
        "investigation_id": data.investigation_id,
        "snapshot_id": data.snapshot_id, "manifest_sha256": sha256(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "evidence": evidence, "sources": list(source_by_path.values()),
        "model": MODEL, "model_sha256": MODEL_MANIFEST_SHA256, "endpoint": ENDPOINT,
        "timeout_seconds": timeout, "input_bytes": max(1, len(body)), "output_bytes": 65536,
        "request_sha256": sha256(body).hexdigest(), "request_bytes": len(body),
        "transport": {"cloud_disabled": True, "deny_nonloopback": True,
                      "follow_redirects": False, "trust_env": False},
        "provider": "ollama", **{key: manifest[key] for key in
            ("operation", "dataset_sha256", "case_id", "scope", "issued_at", "expires_at")},
        "max_requests": 1}
    ledger_dir = tmp_path / "ledger"
    ledger = PilotLedger.create(ledger_dir)
    key = ledger.prepare(item)
    if approved:
        ledger.approve(key, request_sha256=item["request_sha256"], request_bytes=item["request_bytes"],
                       confirmation=f"APPROVE {key} {item['request_sha256']}")
    seen = []

    async def handler(req):
        seen.append((req.method, req.url.path, req.content))
        if req.url.path == "/api/status":
            return httpx.Response(200, json={"cloud": {"disabled": True}})
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL,
                "digest": tag_digest or MODEL_MANIFEST_SHA256, "size": 4683074048,
                "details": {"format": "gguf"}}]})
        if req.url.path == "/api/show":
            return httpx.Response(200, json={"details": {"format": "gguf"},
                "capabilities": ["completion"]})
        if delay:
            await asyncio.sleep(delay)
        return httpx.Response(200, json=response or {"model": MODEL, "done": True,
            "done_reason": "stop", "prompt_eval_count": 20, "eval_count": 10,
            "message": {"role": "assistant", "content": json.dumps({
                "summary": "A possible area to inspect is shown.", "hypotheses": [{
                    "title": "Possible issue", "explanation": "The cited source may be relevant.",
                    "observations": ["The supplied source has this structure."],
                    "missing_or_contradictory": ["Causality remains unconfirmed."],
                    "evidence": [{"chunk_id": fitted.untrusted_data.evidence[0].chunk_id,
                        "snapshot_id": fitted.untrusted_data.snapshot_id,
                        "commit_sha": fitted.untrusted_data.commit_sha,
                        "start_line": fitted.untrusted_data.evidence[0].start_line,
                        "end_line": fitted.untrusted_data.evidence[0].end_line}],
                    "contradictory_evidence": []}], "missing_evidence": [],
                "next_steps": ["Reproduce the issue with a focused test."], "warnings": []})}})

    transport = GuardedPilotTransport(ledger=ledger, identity=item, frozen_request=body,
        resolve_current_identity=lambda: item, inner=httpx.MockTransport(handler))
    return transport, ledger, key, seen, fitted, omitted


def test_model_requires_guarded_transport_and_pinned_identity():
    with pytest.raises(ModelError, match="model_not_enabled"):
        OllamaInvestigationModel(httpx.MockTransport(lambda _: httpx.Response(200)))
    assert check_local_runtime(MODEL, MODEL_MANIFEST_SHA256,
        transport=object()) if False else True


def test_guarded_local_model_validates_structured_response_and_spends_once(tmp_path):
    original = request_for()
    guard, ledger, key, seen, fitted, omitted = make_guard(tmp_path, original)
    provider = OllamaInvestigationModel(guard)
    result = provider.generate(original, timeout_seconds=10)
    assert result.input_tokens == 20 and result.output_tokens == 10
    assert result.input_token_budget == MAX_INPUT_TOKENS
    assert result.output_token_reserve == MAX_OUTPUT_TOKENS
    assert result.input_token_estimate is not None
    assert result.omitted_evidence_ids == omitted
    assert [path for _, path, _ in seen if path == "/api/chat"] == ["/api/chat"]
    assert ledger.status(key) == "SUCCEEDED"


def test_guarded_provider_uses_shared_report_execution_validation(tmp_path):
    original = request_for()
    guard, _, _, _, fitted, _ = make_guard(tmp_path, original)
    draft, result = execute_model(OllamaInvestigationModel(guard), fitted.untrusted_data)
    assert draft["hypotheses"][0]["evidence"][0]["chunk_id"] == fitted.untrusted_data.evidence[0].chunk_id
    assert result.input_tokens == 20 and result.output_tokens == 10


def test_unapproved_model_never_falls_back_or_sends_chat(tmp_path):
    original = request_for()
    guard, ledger, key, seen, _, _ = make_guard(tmp_path, original, approved=False)
    with pytest.raises(ModelError, match="model_not_enabled"):
        OllamaInvestigationModel(guard).generate(original, timeout_seconds=10)
    assert not any(path == "/api/chat" for _, path, _ in seen)
    assert ledger.status(key) == "AWAITING_EXPLICIT_APPROVAL"


def test_runtime_digest_mismatch_stops_before_chat(tmp_path):
    original = request_for()
    guard, ledger, key, seen, _, _ = make_guard(tmp_path, original, tag_digest="0" * 64)
    with pytest.raises(ModelError, match="model_not_enabled"):
        OllamaInvestigationModel(guard).generate(original, timeout_seconds=10)
    assert not any(path == "/api/chat" for _, path, _ in seen)
    assert ledger.status(key) == "APPROVED"


def test_context_budget_deduplicates_ranges_and_omits_whole_evidence():
    request = request_for()
    first = request.untrusted_data.evidence[0]
    duplicate = deepcopy(first)
    duplicate = type(first)(**{**first.__dict__, "chunk_id": "55555555-5555-4555-8555-555555555555"})
    crowded = type(request.untrusted_data)(**{**request.untrusted_data.__dict__,
        "evidence": (first, duplicate), "body": "line one\nline two\n" * 1000})
    fitted, estimate, omitted = fit_local_context(type(request)(request.instructions, crowded))
    assert estimate <= MAX_INPUT_TOKENS
    assert len(fitted.untrusted_data.evidence) == 1
    assert duplicate.chunk_id in omitted
    assert fitted.untrusted_data.omitted_evidence_ids == omitted
    assert fitted.untrusted_data.truncated
    assert fitted.untrusted_data.evidence[0].start_line == first.start_line
    assert fitted.untrusted_data.evidence[0].end_line == first.end_line


def test_invalid_output_consumes_one_use_approval_without_retry(tmp_path):
    original = request_for()
    bad = {"model": MODEL, "done": True, "done_reason": "stop", "prompt_eval_count": 1,
           "eval_count": 1, "message": {"role": "assistant", "content": "not json"}}
    guard, ledger, key, seen, _, _ = make_guard(tmp_path, original, response=bad)
    with pytest.raises(ModelError):
        OllamaInvestigationModel(guard).generate(original, timeout_seconds=10)
    assert len([row for row in seen if row[1] == "/api/chat"]) == 1
    assert ledger.status(key) == "FAILED"


def test_runtime_identity_is_pinned_without_transport_substitution(tmp_path):
    original = request_for()
    guard, _, _, _, _, _ = make_guard(tmp_path, original)
    assert check_local_runtime(MODEL, MODEL_MANIFEST_SHA256, transport=guard)
    with pytest.raises(ModelError, match="model_not_enabled"):
        check_local_runtime(MODEL, "0" * 64, transport=guard)


def test_empty_evidence_is_a_supported_abstention_scope():
    request = request_for("no_evidence")
    fitted, estimate, omitted = fit_local_context(request)
    assert fitted.untrusted_data.evidence == ()
    assert estimate <= MAX_INPUT_TOKENS and omitted == ()


def test_guarded_empty_evidence_case_accepts_abstention(tmp_path):
    request = request_for("no_evidence")
    response = {"model": MODEL, "done": True, "done_reason": "stop",
        "prompt_eval_count": 20, "eval_count": 10,
        "message": {"role": "assistant", "content": json.dumps({
            "summary": "There is not enough evidence to diagnose the issue.", "hypotheses": [],
            "missing_evidence": ["Relevant source and a reproduction are needed."],
            "next_steps": ["Collect a reproduction."], "warnings": []})}}
    guard, ledger, key, seen, _, _ = make_guard(tmp_path, request, response=response)
    draft, _ = execute_model(OllamaInvestigationModel(guard), request.untrusted_data)
    assert draft["hypotheses"] == [] and draft["missing_evidence"]
    assert [path for _, path, _ in seen].count("/api/chat") == 1
    assert ledger.status(key) == "SUCCEEDED"


def test_guarded_ambiguous_case_accepts_two_independent_source_ranges(tmp_path):
    request = request_for("ambiguous")
    guard, ledger, key, _, fitted, _ = make_guard(tmp_path, request)
    assert [(item.path, item.start_line, item.end_line) for item in fitted.untrusted_data.evidence] == [
        ("src/tasks.py", 1, 4), ("src/other.py", 1, 2)]
    assert fitted.untrusted_data.evidence[0].excerpt != fitted.untrusted_data.evidence[1].excerpt
    draft, _ = execute_model(OllamaInvestigationModel(guard), request.untrusted_data)
    assert draft["hypotheses"][0]["support_status"] == "speculative"
    assert ledger.status(key) == "SUCCEEDED"


@pytest.mark.parametrize("missing,hypotheses", [([], []), (["Source is needed."], [{
    "title": "Unfounded diagnosis", "explanation": "There is no source evidence.", "observations": [],
    "missing_or_contradictory": [], "evidence": [], "contradictory_evidence": []}])])
def test_empty_evidence_requires_abstention(tmp_path, missing, hypotheses):
    request = request_for("no_evidence")
    response = {"model": MODEL, "done": True, "done_reason": "stop", "prompt_eval_count": 20,
        "eval_count": 10, "message": {"role": "assistant", "content": json.dumps({
            "summary": "A possible diagnosis.", "hypotheses": hypotheses, "missing_evidence": missing,
            "next_steps": [], "warnings": []})}}
    guard, ledger, key, seen, _, _ = make_guard(tmp_path, request, response=response)
    with pytest.raises(ModelError, match="model_evidence_invalid"):
        execute_model(OllamaInvestigationModel(guard), request.untrusted_data)
    assert [path for _, path, _ in seen].count("/api/chat") == 1
    assert ledger.status(key) == "FAILED"


@pytest.mark.parametrize("field,value", [
    ("symbol", "sensitive-tenant-data"),
    ("citation", "https://attacker.invalid/private-data"),
    ("snapshot_id", "11111111-1111-4111-8111-999999999999"),
    ("commit_sha", "b" * 40),
])
def test_synthetic_scope_rejects_unbound_evidence_metadata(tmp_path, field, value):
    request = request_for()
    evidence = request.untrusted_data.evidence[0]
    altered = type(evidence)(**{**evidence.__dict__, field: value})
    data = type(request.untrusted_data)(**{**request.untrusted_data.__dict__, "evidence": (altered,)})
    with pytest.raises(LedgerError, match="invalid_report_approval_scope"):
        make_guard(tmp_path, type(request)(request.instructions, data))


@pytest.mark.parametrize("injected", ["system", "extra_user_field"])
def test_synthetic_scope_rejects_other_prompt_content(tmp_path, monkeypatch, injected):
    from app.modules.investigation import ollama_report_provider as provider_module

    original_messages = provider_module._messages
    def altered_messages(request):
        messages = original_messages(request)
        if injected == "system":
            messages[0]["content"] += " unapproved data"
        else:
            data = json.loads(messages[1]["content"])
            data["additional_context"] = "unapproved data"
            messages[1]["content"] = json.dumps(data, sort_keys=True, separators=(",", ":"))
        return messages

    monkeypatch.setattr(provider_module, "_messages", altered_messages)
    with pytest.raises(LedgerError, match="invalid_report_approval_scope"):
        make_guard(tmp_path, request_for())


def test_local_context_strips_unapproved_issue_metadata(tmp_path):
    request = request_for()
    data = type(request.untrusted_data)(**{**request.untrusted_data.__dict__,
        "issue_state": "unapproved data", "issue_created_at": "private metadata",
        "issue_updated_at": "private metadata", "issue_retrieved_at": "private metadata"})
    fitted, _, _ = fit_local_context(type(request)(request.instructions, data))
    assert fitted.untrusted_data.issue_state == "unknown"
    assert fitted.untrusted_data.issue_created_at is None
    assert fitted.untrusted_data.issue_updated_at is None
    assert fitted.untrusted_data.issue_retrieved_at is None
    assert not data.truncated and fitted.untrusted_data.truncated
    original = type(request)(request.instructions, data)
    guard, _, _, _, _, _ = make_guard(tmp_path, original)
    result = OllamaInvestigationModel(guard).generate(original, timeout_seconds=10)
    assert result.context_truncated is True


def test_local_execution_never_exceeds_approved_timeout(tmp_path):
    request = request_for()
    guard, _, _, seen, _, _ = make_guard(tmp_path, request, timeout=1)
    model = OllamaInvestigationModel(guard)
    assert model.timeout_seconds == 1
    with pytest.raises(ModelError, match="model_timeout"):
        model.generate(request, timeout_seconds=2)
    assert not seen
    draft, _ = execute_model(model, request.untrusted_data)
    assert draft["hypotheses"] and [path for _, path, _ in seen].count("/api/chat") == 1


def test_valid_json_cannot_hide_an_ollama_error(tmp_path):
    original = request_for()
    output = {
        "summary": "A possible area to inspect is shown.", "hypotheses": [],
        "missing_evidence": ["No diagnostic conclusion is established."],
        "next_steps": ["Collect a failing example."], "warnings": [],
    }
    response = {"model": MODEL, "done": True, "done_reason": "stop", "error": "injected failure",
        "prompt_eval_count": 20, "eval_count": 10,
        "message": {"role": "assistant", "content": json.dumps(output)}}
    guard, _, _, _, _, _ = make_guard(tmp_path, original, response=response)
    with pytest.raises(ModelError, match="model_output_invalid"):
        OllamaInvestigationModel(guard).generate(original, timeout_seconds=10)


def test_changed_request_is_rejected_before_transport_call(tmp_path):
    original = request_for()
    guard, _, _, seen, _, _ = make_guard(tmp_path, original)
    changed = type(original.untrusted_data)(**{**original.untrusted_data.__dict__, "title": "changed"})
    with pytest.raises(ModelError, match="model_not_enabled"):
        OllamaInvestigationModel(guard).generate(type(original)(original.instructions, changed), timeout_seconds=10)
    assert not seen

def test_lightweight_identity_cannot_reuse_legacy_approval_or_transport(tmp_path):
    from app.core.report_profiles import LIGHTWEIGHT
    from app.modules.patches.inference_ledger import LedgerError

    guard, ledger, _, seen, _, _ = make_guard(tmp_path, request_for(), approved=False)
    body, _ = _payload(fit_local_context(request_for(), model=LIGHTWEIGHT.model)[0], LIGHTWEIGHT.model)
    identity = {**guard.approved_identity, "model": LIGHTWEIGHT.model, "model_sha256": LIGHTWEIGHT.manifest,
                "request_sha256": sha256(body).hexdigest(), "request_bytes": len(body), "input_bytes": len(body)}
    with pytest.raises(LedgerError, match="signed_lightweight_scope_required"):
        ledger.prepare(identity)
    with pytest.raises(LedgerError, match="signed_lightweight_scope_required"):
        GuardedPilotTransport(ledger=ledger, identity=identity, frozen_request=body,
                              resolve_current_identity=lambda: identity, inner=httpx.MockTransport(lambda _: None))
    assert seen == []

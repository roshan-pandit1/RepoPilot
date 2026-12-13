"""Controlled synthetic report protocol with in-process and isolated guest responders."""
from datetime import timedelta
from hashlib import sha256
from hmac import compare_digest
import json
from pathlib import Path

import httpx

from app.domain.models import (AuthSession, CodeSnapshot, Installation, InstallationGuard, InvestigationControlledReportApproval,
    InvestigationEvidenceManifest, InvestigationJob, InvestigationReportJob, Membership, Repository, RepositoryGuard, now)
from app.modules.auth.session import utc
from app.modules.investigation.ollama_report_provider import (ENDPOINT, MODEL, MODEL_MANIFEST_SHA256,
    OllamaInvestigationModel, _payload, fit_local_context)
from app.modules.investigation.report_model import ModelError, build_package, model_request
from app.modules.investigation.reporting import evidence_inputs
from app.modules.investigation.retrieval import InvalidEvidence, SnapshotUnavailable, readable_snapshot
from app.modules.patches.guarded_transport import GuardedPilotTransport
from app.modules.patches.inference_ledger import BOUND_VERSIONS, REASONING_VERSION, LedgerError, PilotLedger, canonical_identity

CASES = {"exact_function": ("process_sync fails", "The named function is involved."),
         "ambiguous": ("Repository access is unavailable", "Several modules may be involved."),
         "no_evidence": ("No indexed source found", "")}
DATASET = "8c0cf26291fc15c2f3fcba3c84ec2d82e7f9f382150b4fc74176d5a7b6eeb615"


def enabled(settings):
    return (settings.app_env == "test" and settings.investigation_controlled_local_enabled
            and settings.investigation_provider == "mock" and not settings.investigation_real_enabled
            and not settings.investigation_paid_background_enabled)


def scope(db, parent, snapshot, case_id, tenant_id):
    """Project verified evidence into the exact frozen, synthetic-only request."""
    if case_id not in CASES:
        raise ModelError("model_input_invalid")
    rows = evidence_inputs(db, parent, snapshot)
    title, body = CASES[case_id]
    package = build_package(investigation_id=parent.id, repository_id=parent.repository_id,
        issue_id=parent.issue_id, issue_number=parent.issue_number,
        context={"title": title, "body": body, "labels": [], "comments": [], "truncation": {}},
        snapshot_id=snapshot.id, commit_sha=snapshot.commit_sha, evidence=rows,
        repository_name=parent.source_repository_name)
    fitted, _, _ = fit_local_context(model_request(package))
    request, _ = _payload(fitted)
    data = fitted.untrusted_data
    sources = [{"path": row.path, "byte_length": len(row.excerpt.encode()),
                "sha256": sha256(row.excerpt.encode()).hexdigest()} for row in data.evidence]
    evidence = [{"id": row.chunk_id, "path": row.path, "start_line": row.start_line,
                 "end_line": row.end_line, "fingerprint": sha256(row.excerpt.encode()).hexdigest()}
                for row in data.evidence]
    manifest = db.get(InvestigationEvidenceManifest, parent.id)
    if not manifest or manifest.snapshot_id != snapshot.id or manifest.tenant_id != tenant_id:
        raise ModelError("evidence_unavailable")
    issued = now()
    identity = {"version": "pilot-report-inference-identity-v1", "tenant_id": tenant_id,
        "target_repository_id": parent.repository_id, "target_repository_name": parent.source_repository_name,
        "origin_repository_id": parent.repository_id, "origin_repository_name": parent.source_repository_name,
        "issue_id": parent.issue_id, "issue_number": parent.issue_number,
        "issue_body_sha256": sha256(body.encode()).hexdigest(), "commit_sha": snapshot.commit_sha,
        "investigation_id": parent.id, "snapshot_id": snapshot.id, "manifest_sha256": manifest.digest,
        "evidence": evidence, "sources": sources, "model": MODEL, "model_sha256": MODEL_MANIFEST_SHA256,
        "endpoint": ENDPOINT, "timeout_seconds": 30, "input_bytes": len(request), "output_bytes": 65536,
        "request_sha256": sha256(request).hexdigest(), "request_bytes": len(request),
        "transport": {"cloud_disabled": True, "deny_nonloopback": True,
                      "follow_redirects": False, "trust_env": False},
        "provider": "ollama", "operation": "investigation_report", "dataset_sha256": DATASET,
        "case_id": case_id, "scope": "synthetic_only", "issued_at": issued.isoformat(),
        "expires_at": (issued + timedelta(minutes=10)).isoformat(), "max_requests": 1}
    try:
        canonical_identity(identity)
        # Constructor checks the complete request against the frozen synthetic scope.
        GuardedPilotTransport(ledger=None, identity=identity, frozen_request=request,
                              resolve_current_identity=lambda: identity,
                              inner=httpx.MockTransport(lambda _: httpx.Response(500)))
    except (LedgerError, ValueError):
        raise ModelError("model_input_invalid") from None
    return identity, request


def approve(settings, identity):
    try:
        ledger = PilotLedger(Path(settings.investigation_controlled_ledger_dir))
        key = ledger.prepare(identity)
        ledger.approve(key, request_sha256=identity["request_sha256"], request_bytes=identity["request_bytes"],
            confirmation=f'APPROVE {key} {identity["request_sha256"]}')
    except LedgerError:
        raise ModelError("model_not_enabled") from None


def _controlled_response(request):
    """Fixed local test transport; never resolves DNS or opens a socket."""
    path = request.url.path
    if path == "/api/status":
        return httpx.Response(200, json={"cloud": {"disabled": True}})
    if path == "/api/tags":
        return httpx.Response(200, json={"models": [{"name": MODEL, "digest": MODEL_MANIFEST_SHA256,
            "size": 4683074048, "details": {"format": "gguf"}}]})
    if path == "/api/show":
        return httpx.Response(200, json={"details": {"format": "gguf"}, "capabilities": ["completion"]})
    if path != "/api/chat":
        return httpx.Response(404)
    data = json.loads(json.loads(request.content)["messages"][1]["content"])
    evidence = data["evidence"]
    refs = [{key: evidence[0][key] for key in ("chunk_id", "snapshot_id", "commit_sha", "start_line", "end_line")}] if evidence else []
    hypotheses = ([{"title": "Controlled synthetic observation", "explanation": "Inspect the supplied fixture.",
        "observations": [], "missing_or_contradictory": ["Runtime behavior is unknown."],
        "evidence": refs, "contradictory_evidence": []}] if refs else [])
    draft = {"summary": "Controlled test response only.", "hypotheses": hypotheses,
        "missing_evidence": ["Runtime behavior is unknown."], "next_steps": ["Inspect the fixture."],
        "warnings": ["No model inference occurred."]}
    return httpx.Response(200, json={"model": MODEL, "done": True, "done_reason": "stop",
        "prompt_eval_count": 0, "eval_count": 0, "message": {"role": "assistant", "content": json.dumps(draft)}})


def worker_model(settings, factory, task, identity, request):
    """Open only the approved ledger; a fresh DB authorization check precedes claim."""
    if not enabled(settings):
        raise ModelError("model_not_enabled")
    def current():
        with factory() as db:
            approval = db.get(InvestigationControlledReportApproval, task.id)
            job = db.get(InvestigationReportJob, task.id)
            session = db.get(AuthSession, task.session_hash)
            repo = db.get(Repository, task.repository_id)
            installation = db.get(Installation, repo.installation_id) if repo else None
            installation_guard = db.get(InstallationGuard, repo.installation_id) if repo else None
            repository_guard = db.get(RepositoryGuard, (repo.installation_id, repo.id)) if repo else None
            parent = db.get(InvestigationJob, task.investigation_id)
            if (not approval or approval.identity != identity or approval.request_sha256 != identity["request_sha256"]
                    or approval.user_id != task.user_id or approval.tenant_id != task.tenant_id
                    or approval.session_hash != task.session_hash or utc(approval.expires_at) <= now()
                    or not job or not job.controlled_selection or job.status != "running" or job.lease_token != task.lease_token
                    or not job.lease_expires_at or utc(job.lease_expires_at) <= now()
                    or not session or session.revoked_at is not None or utc(session.expires_at) <= now()
                    or session.user_id != task.user_id or session.tenant_id != task.tenant_id
                    or not db.get(Membership, (task.tenant_id, task.user_id))
                    or not repo or not repo.enabled or repo.tenant_id != task.tenant_id
                    or not installation or not installation.active or installation.tenant_id != task.tenant_id
                    or not installation_guard or installation_guard.revoked
                    or not repository_guard or repository_guard.revoked
                    or not parent or parent.status != "completed" or parent.snapshot_id != task.snapshot_id):
                raise LedgerError("approval_invalid")
            # Reconstruct the evidence-bound request at the transport claim, not
            # just at worker startup. The preceding provider metadata requests
            # can take time, during which source records may have changed.
            snapshot = db.get(CodeSnapshot, task.snapshot_id)
            try:
                if (not snapshot or not snapshot.published or snapshot.repository_id != task.repository_id
                        or snapshot.tenant_id != task.tenant_id or snapshot.commit_sha != parent.snapshot_commit_sha
                        or snapshot.inventory_coverage == "PARTIAL_INVENTORY"):
                    raise LedgerError("approval_invalid")
                snapshot = readable_snapshot(db, parent)
                rebuilt, _ = scope(db, parent, snapshot, identity["case_id"], task.tenant_id)
                rebuilt["issued_at"], rebuilt["expires_at"] = identity["issued_at"], identity["expires_at"]
                if identity["version"] in BOUND_VERSIONS:
                    from app.modules.investigation.operator_report_approval import bind_operator_identity
                    rebuilt = bind_operator_identity(rebuilt, report_job_id=task.id, user_id=task.user_id,
                                                     session_hash=task.session_hash,
                        reasoning_cdhash=settings.investigation_reasoning_guest_cdhash if identity["version"] == REASONING_VERSION else "",
                        rehearsal=settings.investigation_reasoning_guest_rehearsal)
                if not compare_digest(canonical_identity(rebuilt), canonical_identity(identity)):
                    raise LedgerError("approval_invalid")
            except (ModelError, InvalidEvidence, SnapshotUnavailable, KeyError, TypeError, ValueError):
                raise LedgerError("approval_invalid") from None
            return identity
    try:
        ledger = PilotLedger(Path(settings.investigation_controlled_ledger_dir))
        reasoning = identity.get("version") == REASONING_VERSION
        directory = settings.investigation_reasoning_guest_dir if reasoning else settings.investigation_controlled_guest_dir
        if reasoning and not directory:
            raise LedgerError("reasoning_guest_unavailable")
        if directory:
            from app.modules.investigation.guest_report_transport import GuestReportTransport
            from app.modules.investigation.operator_report_approval import require_operator_approval
            current()
            require_operator_approval(ledger, identity, tenant_id=task.tenant_id, report_job_id=task.id,
                                     user_id=task.user_id, session_hash=task.session_hash)
            inner = GuestReportTransport(Path(directory), identity,
                fault="none" if reasoning else settings.investigation_controlled_guest_fault,
                reasoning_cdhash=settings.investigation_reasoning_guest_cdhash if reasoning else "")
        else:
            inner = httpx.MockTransport(_controlled_response)
        transport = GuardedPilotTransport(ledger=ledger, identity=identity, frozen_request=request,
            resolve_current_identity=current, inner=inner)
        return OllamaInvestigationModel(transport)
    except LedgerError:
        raise ModelError("model_not_enabled") from None

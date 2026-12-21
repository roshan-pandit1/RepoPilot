"""Job/principal binding helpers for operator-approved synthetic reports.

The authenticated application supplies the ownership fields. Only the separate
operator ledger action can authorize a prepared request.
"""
from hashlib import sha256
from hmac import compare_digest
import re
from uuid import UUID

from app.modules.patches.inference_ledger import BOUND_VERSIONS, REASONING_VERSION, LedgerError, PilotLedger, canonical_identity

_SESSION = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = "pilot-report-operator-identity-v2"
_PURPOSE = "operator-synthetic-report-only"
_DOMAIN = b"repopilot-report-session-binding-v1\0"


def _session_binding(session_hash: str) -> str:
    if not isinstance(session_hash, str) or not _SESSION.fullmatch(session_hash):
        raise LedgerError("binding_invalid")
    return sha256(_DOMAIN + bytes.fromhex(session_hash)).hexdigest()


def _job_id(value: str) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def bind_operator_identity(identity: dict, *, report_job_id: str, user_id: int,
                           session_hash: str, reasoning_cdhash: str = "", rehearsal: bool = False) -> dict:
    """Bind a reviewed synthetic request to the authenticated job owner.

    The resulting non-secret identity never includes a raw session hash. Its
    version is distinct from controlled-response approval, so ledger entries
    cannot be reclassified. This function creates no approval and sends nothing.
    """
    if not isinstance(identity, dict) or identity.get("version") != "pilot-report-inference-identity-v1":
        raise LedgerError("binding_invalid")
    canonical_identity(identity)
    if not _job_id(report_job_id) or type(user_id) is not int or not 0 < user_id < 2**63:
        raise LedgerError("binding_invalid")
    bound = {**identity, "version": REASONING_VERSION if reasoning_cdhash else _VERSION, "report_job_id": report_job_id,
             "report_user_id": user_id, "session_binding_sha256": _session_binding(session_hash),
             "approval_purpose": "operator-local-reasoning-only" if reasoning_cdhash else _PURPOSE}
    if reasoning_cdhash:
        bound.update(supervisor_cdhash=reasoning_cdhash, response_kind="controlled" if rehearsal else "ollama")
    canonical_identity(bound)
    return bound


def require_binding(identity: dict, *, tenant_id: int, report_job_id: str, user_id: int,
                    session_hash: str) -> None:
    """Reject a changed user, tenant, session or report job before ledger use."""
    if not isinstance(identity, dict) or identity.get("version") not in BOUND_VERSIONS:
        raise LedgerError("binding_invalid")
    canonical_identity(identity)
    if (type(tenant_id) is not int or identity["tenant_id"] != tenant_id
            or identity["report_job_id"] != report_job_id or identity["report_user_id"] != user_id
            or type(user_id) is not int or not _job_id(report_job_id)
            or not compare_digest(identity["session_binding_sha256"], _session_binding(session_hash))):
        raise LedgerError("binding_invalid")


def prepare_operator_request(ledger: PilotLedger, identity: dict, *, tenant_id: int,
                             report_job_id: str, user_id: int, session_hash: str) -> str:
    """Prepare only; it does not invoke the ledger's operator approval method."""
    if type(ledger) is not PilotLedger:
        raise LedgerError("binding_invalid")
    require_binding(identity, tenant_id=tenant_id, report_job_id=report_job_id,
                    user_id=user_id, session_hash=session_hash)
    return ledger.prepare(identity)


def require_operator_approval(ledger: PilotLedger, identity: dict, *, tenant_id: int,
                              report_job_id: str, user_id: int, session_hash: str) -> str:
    """Require a separately approved exact identity without consuming it."""
    if type(ledger) is not PilotLedger:
        raise LedgerError("binding_invalid")
    require_binding(identity, tenant_id=tenant_id, report_job_id=report_job_id,
                    user_id=user_id, session_hash=session_hash)
    key = sha256(canonical_identity(identity)).hexdigest()
    if ledger.status(key) != "APPROVED":
        raise LedgerError("operator_approval_required")
    return key


def require_current_report_job(db, ledger: PilotLedger, identity: dict, principal, *,
                               lease_token: str | None = None) -> bytes:
    """Recheck a job-bound synthetic approval against current local database state.

    This is a read-only diagnostic prerequisite, not a worker authorization or a
    dispatch mechanism. It does not lock rows, check GitHub access, authenticate
    the daemon or prevent a revocation after return. A future worker must repeat
    those checks with the established fencing and locking contract before sending
    and before publication. This diagnostic never releases a report.
    """
    from app.domain.models import (AuthSession, Installation, InstallationGuard,
        InvestigationControlledReportApproval, InvestigationEvidenceManifest,
        InvestigationJob, InvestigationProviderSelection, InvestigationReportJob,
        Membership, Repository, RepositoryGuard, User, now)
    from app.modules.auth.session import Principal, utc
    from app.modules.investigation.controlled_report import scope
    from app.modules.investigation.report_model import ModelError
    from app.modules.investigation.retrieval import InvalidEvidence, SnapshotUnavailable, readable_snapshot

    if (not isinstance(identity, dict) or not isinstance(principal, Principal)
            or principal.demo or not principal.session_hash):
        raise LedgerError("current_authorization_invalid")
    require_binding(identity, tenant_id=principal.tenant_id, report_job_id=identity.get("report_job_id"),
                    user_id=principal.user_id, session_hash=principal.session_hash)
    task = db.get(InvestigationReportJob, identity["report_job_id"])
    session = db.get(AuthSession, principal.session_hash)
    user = db.get(User, principal.user_id)
    if (not task or task.tenant_id != principal.tenant_id or task.user_id != principal.user_id
            or task.session_hash != principal.session_hash or task.controlled_selection
            or db.get(InvestigationControlledReportApproval, task.id)
            or db.get(InvestigationProviderSelection, task.id)
            or not session or session.revoked_at is not None or utc(session.expires_at) <= now()
            or session.user_id != principal.user_id or session.tenant_id != principal.tenant_id
            or not user or user.github_user_id != principal.github_id
            or not db.get(Membership, (principal.tenant_id, principal.user_id))):
        raise LedgerError("current_authorization_invalid")
    if task.status == "queued":
        if lease_token is not None or task.lease_token is not None or task.attempts != 0:
            raise LedgerError("current_lease_invalid")
    elif task.status == "running":
        if (not _job_id(lease_token) or task.lease_token != lease_token or not task.lease_expires_at
                or utc(task.lease_expires_at) <= now()):
            raise LedgerError("current_lease_invalid")
    else:
        raise LedgerError("current_lease_invalid")
    repo = db.get(Repository, task.repository_id)
    installation = db.get(Installation, repo.installation_id) if repo else None
    installation_guard = db.get(InstallationGuard, repo.installation_id) if repo else None
    repository_guard = db.get(RepositoryGuard, (repo.installation_id, repo.id)) if repo else None
    parent = db.get(InvestigationJob, task.investigation_id)
    if (not repo or not repo.enabled or repo.tenant_id != principal.tenant_id
            or not installation or not installation.active or installation.tenant_id != principal.tenant_id
            or not installation_guard or installation_guard.revoked
            or not repository_guard or repository_guard.revoked
            or not parent or parent.status != "completed" or parent.operation != "code_evidence"
            or parent.user_id != principal.user_id or parent.tenant_id != principal.tenant_id
            or parent.repository_id != repo.id or parent.snapshot_id != task.snapshot_id
            or parent.issue_origin_repository_id is not None or parent.source_repository_name != repo.full_name):
        raise LedgerError("current_authorization_invalid")
    try:
        snapshot = readable_snapshot(db, parent)
        manifest = db.get(InvestigationEvidenceManifest, parent.id)
        if (not snapshot or not snapshot.published or snapshot.inventory_coverage == "PARTIAL_INVENTORY"
                or not manifest or manifest.digest != identity["manifest_sha256"]):
            raise LedgerError("current_evidence_invalid")
        rebuilt, request = scope(db, parent, snapshot, identity["case_id"], principal.tenant_id)
        rebuilt["issued_at"], rebuilt["expires_at"] = identity["issued_at"], identity["expires_at"]
        rebound = bind_operator_identity(rebuilt, report_job_id=task.id, user_id=principal.user_id,
                                        session_hash=principal.session_hash)
        if not compare_digest(canonical_identity(rebound), canonical_identity(identity)):
            raise LedgerError("current_evidence_invalid")
    except (ModelError, InvalidEvidence, SnapshotUnavailable, KeyError, ValueError):
        raise LedgerError("current_evidence_invalid") from None
    require_operator_approval(ledger, identity, tenant_id=principal.tenant_id,
        report_job_id=task.id, user_id=principal.user_id, session_hash=principal.session_hash)
    return request

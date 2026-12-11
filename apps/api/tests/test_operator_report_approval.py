"""Bound operator approval mechanics; no real network or model execution."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.domain.models import (AuthSession, CodeChunk, CodeSnapshot, InstallationGuard,
    InvestigationJob, InvestigationReportJob, Membership, RepositoryGuard, User, now)
from app.modules.auth.session import Principal
from app.modules.investigation.controlled_report import scope
from app.modules.investigation.ollama_report_provider import OllamaInvestigationModel
from app.modules.investigation.operator_report_approval import (
    bind_operator_identity, prepare_operator_request, require_binding, require_current_report_job,
    require_operator_approval,
)
from app.modules.patches.guarded_transport import GuardedPilotTransport
from app.modules.patches.inference_ledger import LedgerError, PilotLedger, canonical_identity
from test_ollama_report_provider import make_guard, request_for
from test_auth_enrollment import github_auth as github_auth
from test_controlled_local_report import controlled_setup as controlled_setup
from test_investigation_reports import request_report

SESSION = "ab" * 32
JOB = "77777777-7777-4777-8777-777777777777"


def prepared(tmp_path):
    request = request_for()
    (tmp_path / "controlled").mkdir()
    source, _, _, _, _, _ = make_guard(tmp_path / "controlled", request)
    identity = bind_operator_identity(source.approved_identity, report_job_id=JOB, user_id=7,
                                      session_hash=SESSION)
    ledger = PilotLedger.create(tmp_path / "operator")
    binding = dict(tenant_id=1, report_job_id=JOB, user_id=7, session_hash=SESSION)
    key = prepare_operator_request(ledger, identity, **binding)
    return request, source, identity, ledger, key, binding


def test_preparation_requires_a_separate_operator_action(tmp_path):
    request, source, identity, ledger, key, binding = prepared(tmp_path)
    assert SESSION not in json.dumps(identity)
    assert identity["version"] == "pilot-report-operator-identity-v2"
    assert ledger.status(key) == "AWAITING_EXPLICIT_APPROVAL"
    with pytest.raises(LedgerError, match="operator_approval_required"):
        require_operator_approval(ledger, identity, **binding)
    # Simulates a distinct local operator action; no HTTP route invokes this.
    ledger.approve(key, request_sha256=identity["request_sha256"], request_bytes=identity["request_bytes"],
                   confirmation=f'APPROVE {key} {identity["request_sha256"]}')
    assert require_operator_approval(ledger, identity, **binding) == key
    guarded = GuardedPilotTransport(ledger=ledger, identity=identity, frozen_request=source._frozen,
        resolve_current_identity=lambda: identity, inner=source._inner)
    result = OllamaInvestigationModel(guarded).generate(request, timeout_seconds=10)
    assert result.input_tokens == 20 and ledger.status(key) == "SUCCEEDED"
    with pytest.raises(LedgerError, match="operator_approval_required"):
        require_operator_approval(ledger, identity, **binding)


@pytest.mark.parametrize("field,value", [("tenant_id", 2), ("report_job_id", str(uuid4())),
    ("user_id", 8), ("session_hash", "cd" * 32)])
def test_changed_owner_or_job_is_rejected_before_ledger_use(tmp_path, field, value):
    _, _, identity, ledger, _, binding = prepared(tmp_path)
    binding[field] = value
    with pytest.raises(LedgerError, match="binding_invalid"):
        require_operator_approval(ledger, identity, **binding)


def test_controlled_approval_cannot_be_reclassified_as_operator_approval(tmp_path):
    request = request_for()
    (tmp_path / "controlled").mkdir()
    controlled, ledger, key, _, _, _ = make_guard(tmp_path / "controlled", request)
    assert ledger.status(key) == "APPROVED"
    with pytest.raises(LedgerError, match="binding_invalid"):
        require_binding(controlled.approved_identity, tenant_id=1, report_job_id=JOB,
                        user_id=7, session_hash=SESSION)
    rebound = bind_operator_identity(controlled.approved_identity, report_job_id=JOB,
                                      user_id=7, session_hash=SESSION)
    # The controlled entry occupies this exact request digest. A second identity
    # cannot be prepared against the same ledger and inherits no approval.
    with pytest.raises(LedgerError):
        ledger.prepare(rebound)
    assert ledger.status(key) == "APPROVED"


def test_operator_identity_cannot_enable_a_real_network_transport(tmp_path):
    _, source, identity, ledger, _, _ = prepared(tmp_path)
    with pytest.raises(LedgerError, match="real_report_transport_not_enabled"):
        GuardedPilotTransport(ledger=ledger, identity=identity, frozen_request=source._frozen,
            resolve_current_identity=lambda: identity, inner=httpx.AsyncHTTPTransport())


def test_expired_identity_and_unrecognized_extra_fields_are_rejected(tmp_path):
    _, _, identity, ledger, _, binding = prepared(tmp_path)
    expired = deepcopy(identity)
    expired["issued_at"] = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    expired["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    with pytest.raises(LedgerError, match="identity_invalid"):
        require_operator_approval(ledger, expired, **binding)
    extra = {**identity, "unexpected": "value"}
    with pytest.raises(LedgerError, match="identity_invalid"):
        canonical_identity(extra)


def _current_fixture(client, factory, controlled_setup, tmp_path, *, approve=True):
    parent_id, _, _ = controlled_setup
    job_id = request_report(client, parent_id)
    with factory() as db:
        task = db.get(InvestigationReportJob, job_id)
        parent = db.get(InvestigationJob, parent_id)
        snapshot = db.get(CodeSnapshot, parent.snapshot_id)
        user = db.get(User, task.user_id)
        principal = Principal(user_id=task.user_id, tenant_id=task.tenant_id,
                              github_id=user.github_user_id, token="synthetic", session_hash=task.session_hash)
        unbound, request = scope(db, parent, snapshot, "exact_function", principal.tenant_id)
        bound = bind_operator_identity(unbound, report_job_id=job_id, user_id=principal.user_id,
                                       session_hash=principal.session_hash)
    ledger = PilotLedger.create(tmp_path / "operator-current")
    binding = dict(tenant_id=principal.tenant_id, report_job_id=job_id,
                   user_id=principal.user_id, session_hash=principal.session_hash)
    key = prepare_operator_request(ledger, bound, **binding)
    if approve:
        ledger.approve(key, request_sha256=bound["request_sha256"], request_bytes=bound["request_bytes"],
                       confirmation=f'APPROVE {key} {bound["request_sha256"]}')
    return parent_id, job_id, principal, bound, ledger, request


def test_current_job_recheck_requires_external_operator_approval(
        client, factory, github_auth, controlled_setup, tmp_path):
    _, job, principal, identity, ledger, expected = _current_fixture(
        client, factory, controlled_setup, tmp_path, approve=False)
    with factory() as db, pytest.raises(LedgerError, match="operator_approval_required"):
        require_current_report_job(db, ledger, identity, principal)
    key = prepare_operator_request(ledger, identity, tenant_id=principal.tenant_id,
        report_job_id=job, user_id=principal.user_id, session_hash=principal.session_hash)
    ledger.approve(key, request_sha256=identity["request_sha256"], request_bytes=identity["request_bytes"],
                   confirmation=f'APPROVE {key} {identity["request_sha256"]}')
    with factory() as db:
        assert require_current_report_job(db, ledger, identity, principal) == expected


@pytest.mark.parametrize("change", ["session", "membership", "installation", "repository", "snapshot",
    "source", "controlled", "github_user", "tenant"])
def test_current_job_recheck_rejects_revoked_or_changed_state(
        client, factory, github_auth, controlled_setup, tmp_path, monkeypatch, change):
    parent_id, job_id, principal, identity, ledger, _ = _current_fixture(
        client, factory, controlled_setup, tmp_path)
    with factory.begin() as db:
        task = db.get(InvestigationReportJob, job_id)
        if change == "session":
            db.get(AuthSession, task.session_hash).revoked_at = now()
        elif change == "installation":
            db.get(InstallationGuard, 901).revoked = True
        elif change == "repository":
            db.get(RepositoryGuard, (901, 902)).revoked = True
        elif change == "snapshot":
            db.get(CodeSnapshot, task.snapshot_id).published = False
        elif change == "source":
            parent = db.get(InvestigationJob, parent_id)
            chunk = db.scalar(select(CodeChunk).where(CodeChunk.repository_id == parent.repository_id))
            chunk.source_text = "def altered():\n    return False\n"
        elif change == "controlled":
            task.controlled_selection = True
    if change == "github_user":
        principal = replace(principal, github_id=principal.github_id + 1)
    elif change == "tenant":
        principal = replace(principal, tenant_id=principal.tenant_id + 1)
    with factory() as db:
        if change == "membership":
            # Existing foreign keys prevent removing a membership while its
            # historical jobs exist. Simulate an absent membership read.
            original_get = db.get
            monkeypatch.setattr(db, "get", lambda model, *args, **kwargs:
                None if model is Membership else original_get(model, *args, **kwargs))
        with pytest.raises(LedgerError):
            require_current_report_job(db, ledger, identity, principal)


def test_current_running_job_requires_its_live_lease(client, factory, github_auth, controlled_setup, tmp_path):
    _, job, principal, identity, ledger, _ = _current_fixture(client, factory, controlled_setup, tmp_path)
    lease = str(uuid4())
    with factory.begin() as db:
        task = db.get(InvestigationReportJob, job)
        task.status, task.lease_token = "running", lease
        task.lease_expires_at = now() + timedelta(minutes=1)
    with factory() as db:
        assert require_current_report_job(db, ledger, identity, principal, lease_token=lease)
        with pytest.raises(LedgerError, match="current_lease_invalid"):
            require_current_report_job(db, ledger, identity, principal, lease_token=str(uuid4()))
    with factory.begin() as db:
        db.get(InvestigationReportJob, job).lease_expires_at = now() - timedelta(seconds=1)
    with factory() as db, pytest.raises(LedgerError, match="current_lease_invalid"):
        require_current_report_job(db, ledger, identity, principal, lease_token=lease)

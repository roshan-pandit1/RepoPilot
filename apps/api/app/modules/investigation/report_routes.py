"""Explicit report requests and authorized read-only report access."""
from datetime import datetime
import json
import re
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.models import (AuthSession, Installation, InstallationGuard, InvestigationControlledReportApproval, InvestigationExecutorApproval, InvestigationExperiment, InvestigationJob,
                               InvestigationProviderSelection, InvestigationRealReport, InvestigationReport, InvestigationReportJob, InvestigationReportOutbox,
                               InvestigationUsageReservation, Membership, Repository, RepositoryGuard, now)
from app.infra.database import get_db
from app.modules.auth.session import Principal, principal, require_csrf, utc
from app.modules.github.client import GitHubClient, get_github_client
from app.modules.github.guards import installation_guard, repository_guard
from app.modules.github.issue_context import authorize
from app.modules.investigation.report_model import ModelError
from app.modules.investigation.retrieval import InvalidEvidence, SnapshotUnavailable, readable_snapshot
from app.modules.investigation.reporting import evidence_inputs, render_report_payload
from app.modules.investigation.reporting_config import real_provider_enabled
from app.modules.investigation.usage_ledger import experiment_is_eligible
from app.core.config import get_settings

router = APIRouter(prefix='/v1/repositories')


class EvidenceCitation(BaseModel):
    chunk_id: str
    snapshot_id: str
    commit_sha: str
    start_line: int
    end_line: int
    path: str
    symbol: str | None
    url: str


class HypothesisView(BaseModel):
    title: str
    explanation: str
    observations: list[str]
    missing_or_contradictory: list[str]
    evidence: list[EvidenceCitation]
    contradictory_evidence: list[EvidenceCitation]
    support_status: Literal['speculative', 'unsupported']
    uncertainty: Literal['high']


class ReportContextMetadata(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: Literal['ollama-report-context-v1']
    input_token_estimate: int = Field(ge=0, le=4096)
    input_token_budget: Literal[4096]
    output_token_reserve: Literal[1024]
    omitted_evidence_ids: list[str] = Field(max_length=30)
    execution_mode: Literal['controlled'] | None = None

    @field_validator('omitted_evidence_ids')
    @classmethod
    def valid_omitted_ids(cls, values):
        if (len(values) != len(set(values))
                or any(not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', value)
                       for value in values)):
            raise ValueError('invalid evidence identifier')
        return values


class ReportView(BaseModel):
    investigation_id: str
    repository_id: str
    issue_id: str
    issue_number: int
    snapshot_id: str
    commit_sha: str
    provider: Literal['mock', 'openai', 'ollama', 'groq']
    model: Literal['deterministic-v1', 'gpt-5.6-terra', 'openai/gpt-oss-120b', 'qwen2.5-coder:7b', 'qwen2.5-coder:1.5b']
    status: Literal['completed']
    disclaimer: str
    summary: str
    hypotheses: list[HypothesisView]
    missing_evidence: list[str]
    next_steps: list[str]
    warnings: list[str]
    input_truncated: bool
    snapshot_partial: bool
    input_tokens: int | None
    output_tokens: int | None
    cost_microusd: int | None
    managed_execution_mode: Literal['simulated', 'actual', 'unknown'] | None = None
    context_metadata: ReportContextMetadata | None = None
    created_at: datetime

    @model_validator(mode='after')
    def validate_provider_identity(self):
        expected = {'mock': ('deterministic-v1',), 'openai': ('gpt-5.6-terra',), 'groq': ('openai/gpt-oss-120b',),
                    'ollama': ('qwen2.5-coder:7b', 'qwen2.5-coder:1.5b')}
        if self.model not in expected[self.provider]:
            raise ValueError('provider/model mismatch')
        if (self.provider in ('openai', 'groq')) != (self.managed_execution_mode is not None):
            raise ValueError('provider/execution mode mismatch')
        if (self.provider == 'ollama') != (self.context_metadata is not None):
            raise ValueError('provider/context metadata mismatch')
        return self


class ReportEnvelope(BaseModel):
    report_job_id: str
    status: Literal['held', 'queued', 'running', 'completed', 'failed', 'cancelled']
    approval_state: Literal['pending', 'expired', 'unavailable'] | None = None
    attempts: int
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    report: ReportView | None


class ControlledReportAction(BaseModel):
    """Held synthetic requests distinguish controlled responses from enrolled reasoning jobs."""
    model_config = ConfigDict(extra='forbid')
    action: Literal['preview', 'confirm', 'prepare_operator', 'release_operator', 'abandon_expired_operator',
                    'prepare_reasoning', 'release_reasoning', 'abandon_expired_reasoning']
    case_id: Literal['exact_function', 'ambiguous', 'no_evidence']
    request_sha256: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


async def bounded_report_body(request: Request) -> ControlledReportAction | None:
    """Bound streamed report input before parsing; legacy provider metadata is ignored."""
    content_length = request.headers.get('content-length')
    if content_length is not None:
        try:
            length = int(content_length)
            if length < 0:
                raise ValueError
        except ValueError:
            raise HTTPException(400, 'Invalid request length') from None
        if length > 512:
            raise HTTPException(413, 'Report request too large')
    raw = bytearray()
    async for chunk in request.stream():
        if len(chunk) > 512 - len(raw):
            raise HTTPException(413, 'Report request too large')
        raw.extend(chunk)
    if not raw:
        return None
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = value
        return result
    try:
        body = json.loads(raw, object_pairs_hook=unique_keys,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid number')))
    except (UnicodeError, ValueError, RecursionError):
        raise HTTPException(422, 'Invalid report request') from None
    if isinstance(body, dict):
        provider, model = body.get('provider'), body.get('model')
        if ((isinstance(provider, str) and provider.strip().casefold() == 'ollama')
                or (isinstance(model, str) and model.strip().casefold() in {'qwen2.5-coder:7b', 'qwen2.5-coder:1.5b'})):
            raise HTTPException(422, 'Local provider selection is unavailable')
    # The original route ignored client provider metadata. Preserve that legacy
    # contract while strictly validating any request that asks for test controls.
    if (isinstance(body, dict) and ({'action', 'case_id', 'request_sha256'} & body.keys()
                                   or body.get('provider') == 'controlled')):
        try:
            return ControlledReportAction.model_validate(body)
        except ValidationError:
            raise HTTPException(422, 'Invalid controlled report request') from None
    return None


def parent_and_snapshot(db, repository_id, job_id, identity, name, *, lock_snapshot=False, allow_historical=False):
    parent = db.scalar(select(InvestigationJob).where(InvestigationJob.id == str(job_id),
        InvestigationJob.repository_id == repository_id, InvestigationJob.tenant_id == identity.tenant_id,
        InvestigationJob.user_id == identity.user_id))
    if not parent:
        raise HTTPException(404, 'Investigation not found')
    if parent.operation != 'code_evidence' or parent.status != 'completed':
        raise HTTPException(409, 'Completed evidence investigation required')
    try:
        snapshot = readable_snapshot(db, parent, allow_historical=allow_historical, lock=lock_snapshot)
    except (SnapshotUnavailable, InvalidEvidence):
        snapshot = None
    if not snapshot or name != parent.source_repository_name:
        raise HTTPException(409, 'Snapshot is no longer available')
    return parent, snapshot


def lock_report_read_access(db, repository_id, identity, name):
    """Fence local revocation after the remote check without network calls under locks."""
    session = db.scalar(select(AuthSession).where(AuthSession.id_hash == identity.session_hash)
                        .with_for_update().execution_options(populate_existing=True))
    if (not session or session.revoked_at is not None or utc(session.expires_at) <= now()
            or session.tenant_id != identity.tenant_id or session.user_id != identity.user_id
            or not db.get(Membership, (identity.tenant_id, identity.user_id))):
        raise HTTPException(401, 'Authentication required')
    repo = db.scalar(select(Repository).where(Repository.id == repository_id,
                     Repository.tenant_id == identity.tenant_id).execution_options(populate_existing=True))
    if not repo:
        raise HTTPException(404, 'Repository not found')
    installation_id = repo.installation_id
    ig = db.scalar(select(InstallationGuard).where(InstallationGuard.id == installation_id)
                   .with_for_update().execution_options(populate_existing=True))
    installation = db.scalar(select(Installation).where(Installation.id == installation_id)
                             .with_for_update().execution_options(populate_existing=True))
    rg = db.scalar(select(RepositoryGuard).where(RepositoryGuard.installation_id == installation_id,
                   RepositoryGuard.repository_id == repository_id).with_for_update()
                   .execution_options(populate_existing=True))
    repo = db.scalar(select(Repository).where(Repository.id == repository_id)
                     .with_for_update().execution_options(populate_existing=True))
    if (not ig or ig.revoked or not installation or not installation.active
            or installation.tenant_id != identity.tenant_id or not rg or rg.revoked
            or not repo or not repo.enabled or repo.tenant_id != identity.tenant_id
            or repo.installation_id != installation_id or repo.full_name != name):
        raise HTTPException(404, 'Repository not found')


def _selected_experiment(db, settings, tenant_id):
    """Only server configuration can select a managed experiment."""
    if settings.investigation_provider == 'groq':
        exp = db.get(InvestigationExperiment, settings.investigation_experiment_id)
        if (settings.app_env != 'test' or settings.investigation_paid_background_enabled
                or not experiment_is_eligible(exp, tenant_id, groq=True)
                or settings.investigation_real_enabled != (exp.mode == 'actual')):
            raise HTTPException(503, 'Groq experiment is unavailable')
        return exp
    if settings.investigation_provider != 'openai':
        return None
    if not real_provider_enabled(settings):
        raise HTTPException(503, 'Real report generation is disabled')
    exp = db.get(InvestigationExperiment, settings.investigation_experiment_id)
    if not experiment_is_eligible(exp, tenant_id, actual=True):
        raise HTTPException(503, 'Real report experiment is unavailable')
    return exp


@router.post('/{repository_id}/investigations/{job_id}/report', status_code=202)
def request_report(request: Request, repository_id: int = Path(gt=0, lt=2**63), job_id: UUID = Path(),
                   identity: Principal = Depends(principal), body: ControlledReportAction | None = Depends(bounded_report_body),
                   db: Session = Depends(get_db),
                   github: GitHubClient = Depends(get_github_client)):
    require_csrf(request, identity, db)
    db.rollback()  # Never hold the CSRF row lock during GitHub authorization.
    name = authorize(repository_id, identity, db, github)
    if body is not None:
        from app.modules.investigation.controlled_report import CASES, enabled
        if not enabled(get_settings()):
            raise HTTPException(404, 'Controlled report mode is unavailable')
        prior = db.scalar(select(InvestigationJob).where(InvestigationJob.id == str(job_id),
            InvestigationJob.repository_id == repository_id, InvestigationJob.tenant_id == identity.tenant_id,
            InvestigationJob.user_id == identity.user_id))
        if not prior:
            raise HTTPException(404, 'Investigation not found')
        expected_issue = (prior.issue_id, prior.issue_number, utc(prior.issue_updated_at))
        db.rollback()
        from app.modules.github.client import GitHubFailure
        from app.modules.github.issue_context import IssueData
        try:
            raw_issue = github.issue(identity.token, name, expected_issue[1])
            issue = IssueData.model_validate(raw_issue)
        except (GitHubFailure, ValidationError, TypeError, ValueError):
            raise HTTPException(409, 'Synthetic issue is unavailable') from None
        title, issue_body = CASES[body.case_id]
        if (issue.id != expected_issue[0] or issue.number != expected_issue[1]
                or utc(issue.updated_at) != expected_issue[2] or issue.title != title
                or (issue.body or '') != issue_body or issue.labels or issue.comments != 0):
            raise HTTPException(409, 'Synthetic issue does not match the selected case')
    require_csrf(request, identity, db)
    repo = db.scalar(select(Repository).where(Repository.id == repository_id,
                     Repository.tenant_id == identity.tenant_id))
    if not repo:
        raise HTTPException(404, 'Repository not found')
    installation_id = repo.installation_id
    if installation_guard(db, installation_id).revoked:
        raise HTTPException(404, 'Repository not found')
    installation = db.scalar(select(Installation).where(Installation.id == installation_id).with_for_update())
    if repository_guard(db, installation_id, repository_id).revoked:
        raise HTTPException(404, 'Repository not found')
    repo = db.scalar(select(Repository).where(Repository.id == repository_id)
                     .with_for_update().execution_options(populate_existing=True))
    if (not installation or not installation.active or installation.tenant_id != identity.tenant_id
            or not repo or not repo.enabled or repo.tenant_id != identity.tenant_id
            or repo.installation_id != installation_id or repo.full_name != name):
        raise HTTPException(404, 'Repository not found')
    parent, snapshot = parent_and_snapshot(db, repository_id, job_id, identity, name, lock_snapshot=True)
    if parent.issue_origin_repository_id is not None or snapshot.inventory_coverage == 'PARTIAL_INVENTORY':
        raise HTTPException(409, 'Scoped inference approval is not available')
    try:
        evidence_inputs(db, parent, snapshot)
    except ModelError:
        raise HTTPException(409, 'Evidence is unavailable') from None
    task = db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.investigation_id == parent.id))
    settings = get_settings()
    if body is not None:
        from hmac import compare_digest
        from pathlib import Path as FilePath
        from app.modules.investigation.controlled_report import enabled, scope
        if not enabled(settings):
            raise HTTPException(404, 'Controlled report mode is unavailable')
        from app.modules.patches.inference_ledger import REASONING_VERSION
        reasoning = body.action.endswith('_reasoning')
        if reasoning and not settings.investigation_reasoning_guest_dir:
            raise HTTPException(409, 'Synthetic reasoning guest is unavailable')
        expected_version = REASONING_VERSION if reasoning else 'pilot-report-operator-identity-v2'
        reasoning_cdhash = settings.investigation_reasoning_guest_cdhash if reasoning else ''
        rehearsal = reasoning and settings.investigation_reasoning_guest_rehearsal
        provider_name = 'ollama' if reasoning and not rehearsal else 'controlled'
        if body.action in ('abandon_expired_operator', 'abandon_expired_reasoning'):
            # Recovery preserves the original job and approval: never re-arm a
            # digest, create another report, or silently approve an attempt.
            if identity.demo or not identity.session_hash or body.request_sha256 is not None or not task:
                raise HTTPException(409, 'Expired report request is unavailable')
            approval = db.get(InvestigationControlledReportApproval, task.id)
            if (not task.controlled_selection or task.user_id != identity.user_id
                    or task.session_hash != identity.session_hash or not approval
                    or approval.tenant_id != identity.tenant_id or approval.repository_id != repository_id
                    or approval.user_id != identity.user_id or approval.session_hash != identity.session_hash
                    or not isinstance(approval.identity, dict)
                    or approval.identity.get('version') != expected_version
                    or approval.identity.get('case_id') != body.case_id
                    or approval.request_sha256 != approval.identity.get('request_sha256')
                    or utc(approval.expires_at) > now()):
                raise HTTPException(409, 'Expired report request is unavailable')
            if task.status == 'held':
                # An outbox for a held task is an invariant violation, not a
                # reason to erase a potentially deliverable job.
                if db.get(InvestigationReportOutbox, task.id) is not None:
                    raise HTTPException(409, 'Expired report request cannot be cancelled')
                task.status = 'cancelled'
                task.error_code = 'approval_expired'
                task.completed_at = task.updated_at = now()
            elif task.status != 'cancelled' or task.error_code != 'approval_expired':
                raise HTTPException(409, 'Expired report request cannot be cancelled')
            db.commit()
            return {'report_job_id': task.id, 'status': task.status, 'provider': provider_name}
        if body.action in ('prepare_operator', 'release_operator', 'prepare_reasoning', 'release_reasoning'):
            from app.modules.investigation.operator_report_approval import (
                bind_operator_identity, prepare_operator_request, require_operator_approval,
            )
            from app.modules.patches.inference_ledger import LedgerError, PilotLedger, canonical_identity

            if identity.demo or not identity.session_hash:
                raise HTTPException(403, 'Authenticated session required')
            try:
                ledger = PilotLedger(FilePath(settings.investigation_controlled_ledger_dir))
                if task is None:
                    if body.action not in ('prepare_operator', 'prepare_reasoning') or body.request_sha256 is not None:
                        raise HTTPException(409, 'Prepare the report before approval')
                    local_identity, _ = scope(db, parent, snapshot, body.case_id, identity.tenant_id,
                            model=settings.investigation_reasoning_model if reasoning else 'qwen2.5-coder:7b')
                    task = InvestigationReportJob(id=str(uuid4()), investigation_id=parent.id,
                        snapshot_id=snapshot.id, repository_id=repository_id, tenant_id=identity.tenant_id,
                        user_id=identity.user_id, session_hash=identity.session_hash,
                        controlled_selection=True, status='held')
                    db.add(task)
                    db.flush()
                    bound = bind_operator_identity(local_identity, report_job_id=task.id,
                        user_id=identity.user_id, session_hash=identity.session_hash, reasoning_cdhash=reasoning_cdhash, rehearsal=rehearsal)
                    key = prepare_operator_request(ledger, bound, tenant_id=identity.tenant_id,
                        report_job_id=task.id, user_id=identity.user_id, session_hash=identity.session_hash)
                    db.add(InvestigationControlledReportApproval(job_id=task.id, repository_id=repository_id,
                        tenant_id=identity.tenant_id, user_id=identity.user_id, session_hash=identity.session_hash,
                        identity=bound, request_sha256=bound['request_sha256'],
                        expires_at=datetime.fromisoformat(bound['expires_at'])))
                else:
                    approval = db.get(InvestigationControlledReportApproval, task.id)
                    if (not task.controlled_selection or task.user_id != identity.user_id
                            or task.session_hash != identity.session_hash or not approval
                            or not isinstance(approval.identity, dict)
                            or approval.user_id != identity.user_id or approval.session_hash != identity.session_hash
                            or approval.tenant_id != identity.tenant_id or approval.repository_id != repository_id
                            or approval.identity.get('version') != expected_version
                            or (reasoning and (approval.identity.get('model') != settings.investigation_reasoning_model
                                or approval.identity.get('supervisor_cdhash') != reasoning_cdhash
                                or approval.identity.get('response_kind') != ('controlled' if rehearsal else 'ollama')))
                            or approval.identity.get('case_id') != body.case_id
                            or approval.request_sha256 != approval.identity.get('request_sha256')
                            or utc(approval.expires_at) <= now()):
                        raise HTTPException(409, 'A different report was already requested')
                    bound = approval.identity
                    key = prepare_operator_request(ledger, bound, tenant_id=identity.tenant_id,
                        report_job_id=task.id, user_id=identity.user_id, session_hash=identity.session_hash)
                    if body.action in ('release_operator', 'release_reasoning'):
                        if not body.request_sha256 or not compare_digest(bound['request_sha256'], body.request_sha256):
                            raise HTTPException(409, 'Report confirmation changed')
                        if task.status == 'held':
                            # Rebuild exact evidence and request under the same current-access locks.
                            refreshed, _ = scope(db, parent, snapshot, body.case_id, identity.tenant_id,
                                model=settings.investigation_reasoning_model if reasoning else 'qwen2.5-coder:7b')
                            refreshed['issued_at'], refreshed['expires_at'] = bound['issued_at'], bound['expires_at']
                            refreshed = bind_operator_identity(refreshed, report_job_id=task.id,
                                user_id=identity.user_id, session_hash=identity.session_hash, reasoning_cdhash=reasoning_cdhash, rehearsal=rehearsal)
                            if not compare_digest(canonical_identity(refreshed), canonical_identity(bound)):
                                raise HTTPException(409, 'Report evidence changed')
                            require_operator_approval(ledger, bound, tenant_id=identity.tenant_id,
                                report_job_id=task.id, user_id=identity.user_id, session_hash=identity.session_hash)
                            task.status = 'queued'
                            db.add(InvestigationReportOutbox(job_id=task.id, repository_id=repository_id,
                                tenant_id=identity.tenant_id))
                result = {'report_job_id': task.id, 'status': task.status, 'provider': provider_name,
                          'approval_key': key, 'request_sha256': bound['request_sha256'],
                          'request_bytes': bound['request_bytes']}
                db.commit()
                return result
            except (LedgerError, ModelError, KeyError, TypeError, ValueError):
                db.rollback()
                raise HTTPException(409, 'Operator approval is unavailable or expired') from None
        if task:
            existing = db.get(InvestigationControlledReportApproval, task.id)
            if (not existing or existing.identity.get('case_id') != body.case_id
                    or existing.identity.get('version') == REASONING_VERSION):
                raise HTTPException(409, 'A different report was already requested')
            if body.action == 'confirm' and (not body.request_sha256
                    or not compare_digest(existing.request_sha256, body.request_sha256)):
                raise HTTPException(409, 'Controlled report confirmation changed')
            result = {'report_job_id': task.id, 'status': task.status, 'provider': 'controlled'}
            db.commit()
            return result
        try:
            local_identity, _ = scope(db, parent, snapshot, body.case_id, identity.tenant_id)
        except ModelError:
            raise HTTPException(409, 'Synthetic fixture is unavailable') from None
        if body.action == 'preview':
            if body.request_sha256 is not None:
                raise HTTPException(422, 'Preview does not accept confirmation')
            result = {'provider': 'controlled', 'case_id': body.case_id,
                'request_sha256': local_identity['request_sha256'],
                'message': 'Controlled synthetic test response; no model inference will occur.'}
            db.commit()
            return result
        if not body.request_sha256 or not compare_digest(local_identity['request_sha256'], body.request_sha256):
            raise HTTPException(409, 'Controlled report confirmation changed')
    if not task:
        exp = _selected_experiment(db, settings, identity.tenant_id)
        held = exp is not None and exp.provider == 'groq'
        if held:
            from app.evaluation.experiment_executor import SYNTHETIC_COMMIT, SYNTHETIC_REPORT_REPOSITORY
            if (repository_id, name, installation_id, identity.github_id, parent.issue_id,
                    parent.issue_number, snapshot.commit_sha) != (
                    902, SYNTHETIC_REPORT_REPOSITORY, 901, 77, 990, 5, SYNTHETIC_COMMIT):
                raise HTTPException(403, 'Groq is restricted to the synthetic experiment')
        task = InvestigationReportJob(id=str(uuid4()), investigation_id=parent.id, snapshot_id=snapshot.id,
            repository_id=repository_id, tenant_id=identity.tenant_id, user_id=identity.user_id,
            status='held' if held else 'queued', session_hash=identity.session_hash, controlled_selection=body is not None)
        db.add(task)
        db.flush()
        if body is not None:
            from app.modules.investigation.controlled_report import approve
            try:
                approve(settings, local_identity)
            except ModelError:
                raise HTTPException(503, 'Controlled report approval is unavailable') from None
            db.add(InvestigationControlledReportApproval(job_id=task.id, repository_id=repository_id,
                tenant_id=identity.tenant_id, user_id=identity.user_id, session_hash=identity.session_hash,
                identity=local_identity, request_sha256=local_identity['request_sha256'],
                expires_at=datetime.fromisoformat(local_identity['expires_at'])))
        if exp is not None:
            db.add(InvestigationProviderSelection(job_id=task.id, repository_id=repository_id,
                tenant_id=identity.tenant_id, experiment_id=exp.id))
        if not held:
            db.add(InvestigationReportOutbox(job_id=task.id, repository_id=repository_id, tenant_id=identity.tenant_id))
    selection = db.get(InvestigationProviderSelection, task.id)
    selected = db.get(InvestigationExperiment, selection.experiment_id) if selection else None
    controlled = task.controlled_selection
    selection_approval = db.get(InvestigationControlledReportApproval, task.id) if controlled else None
    from app.modules.patches.inference_ledger import REASONING_VERSION
    reasoning = (selection_approval and selection_approval.identity.get('version') == REASONING_VERSION
                 and selection_approval.identity.get('response_kind') == 'ollama')
    result = {'report_job_id': task.id, 'status': task.status,
              'provider': 'ollama' if reasoning else 'controlled' if controlled else selected.provider if selected else 'mock'}
    db.commit()
    return result


@router.get('/{repository_id}/investigations/{job_id}/report', response_model=ReportEnvelope)
def get_report(repository_id: int = Path(gt=0, lt=2**63), job_id: UUID = Path(),
               identity: Principal = Depends(principal), db: Session = Depends(get_db),
               github: GitHubClient = Depends(get_github_client)):
    name = authorize(repository_id, identity, db, github)
    lock_report_read_access(db, repository_id, identity, name)
    parent, snapshot = parent_and_snapshot(db, repository_id, job_id, identity, name, lock_snapshot=True,
                                           allow_historical=True)
    task = db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.investigation_id == parent.id,
        InvestigationReportJob.tenant_id == identity.tenant_id, InvestigationReportJob.user_id == identity.user_id,
        InvestigationReportJob.repository_id == repository_id))
    if not task:
        raise HTTPException(404, 'Report not found')
    result = {'report_job_id': task.id, 'status': task.status, 'attempts': task.attempts,
              'error_code': task.error_code, 'created_at': task.created_at, 'started_at': task.started_at,
              'completed_at': task.completed_at, 'report': None}
    if task.status == 'held':
        approval = db.scalar(select(InvestigationControlledReportApproval).where(
            InvestigationControlledReportApproval.job_id == task.id,
            InvestigationControlledReportApproval.repository_id == repository_id,
            InvestigationControlledReportApproval.tenant_id == identity.tenant_id,
            InvestigationControlledReportApproval.user_id == identity.user_id,
            InvestigationControlledReportApproval.session_hash == task.session_hash))
        # This is a read-only observation of record presence and expiry, not a
        # ledger authorization check or a promise that release will succeed.
        managed = db.get(InvestigationProviderSelection, task.id)
        result['approval_state'] = ('pending' if managed else 'unavailable' if approval is None else
            'expired' if utc(approval.expires_at) <= now() else 'pending')
    if task.status == 'completed':
        report = db.scalar(select(InvestigationReport).where(InvestigationReport.report_job_id == task.id,
            InvestigationReport.investigation_id == parent.id, InvestigationReport.snapshot_id == snapshot.id,
            InvestigationReport.commit_sha == snapshot.commit_sha, InvestigationReport.repository_id == repository_id,
            InvestigationReport.tenant_id == identity.tenant_id))
        if not report:
            report = db.scalar(select(InvestigationRealReport).where(InvestigationRealReport.report_job_id == task.id,
                InvestigationRealReport.investigation_id == parent.id, InvestigationRealReport.snapshot_id == snapshot.id,
                InvestigationRealReport.commit_sha == snapshot.commit_sha, InvestigationRealReport.repository_id == repository_id,
                InvestigationRealReport.tenant_id == identity.tenant_id))
        if not report:
            raise HTTPException(409, 'Report is unavailable')
        try:
            rows = evidence_inputs(db, parent, snapshot)
            rendered = render_report_payload(report.payload, parent=parent, evidence=rows)
        except ModelError:
            raise HTTPException(409, 'Report is unavailable') from None
        managed_mode = None
        if report.provider in ('openai', 'groq'):
            managed_mode = db.scalar(select(InvestigationUsageReservation.mode).where(
                InvestigationUsageReservation.job_id == task.id, InvestigationUsageReservation.tenant_id == identity.tenant_id,
                InvestigationUsageReservation.investigation_id == parent.id, InvestigationUsageReservation.snapshot_id == snapshot.id,
                InvestigationUsageReservation.repository_id == repository_id, InvestigationUsageReservation.model == report.model,
                InvestigationUsageReservation.state == 'known')) or 'unknown'
        if report.provider == 'groq':
            # A missing or mismatched receipt cannot establish genuine execution.
            executed = db.scalar(select(InvestigationExecutorApproval).where(
                InvestigationExecutorApproval.job_id == task.id,
                InvestigationExecutorApproval.tenant_id == identity.tenant_id,
                InvestigationExecutorApproval.snapshot_id == snapshot.id,
                InvestigationExecutorApproval.provider == report.provider,
                InvestigationExecutorApproval.model == report.model,
                InvestigationExecutorApproval.source_commit == report.commit_sha,
                InvestigationExecutorApproval.state == 'consumed'))
            if not executed or executed.mode != managed_mode:
                managed_mode = 'unknown'
        if managed_mode == 'simulated':
            disclaimer = 'Controlled managed-provider test response. No model inference was performed.'
        elif managed_mode == 'unknown':
            disclaimer = 'The execution mode for this historical report is unverified.'
        elif getattr(report, 'context_metadata', None) and report.context_metadata.get('execution_mode') == 'controlled':
            disclaimer = 'Controlled synthetic test response; no model inference was performed.'
        elif report.provider == 'mock':
            disclaimer = 'Deterministic mock output; not AI reasoning or a diagnosis.'
        else:
            disclaimer = 'Model-generated possibilities require human review; they are not verified diagnoses.'
        result['report'] = {'investigation_id': parent.id, 'repository_id': str(repository_id),
            'issue_id': str(parent.issue_id), 'issue_number': parent.issue_number, 'snapshot_id': snapshot.id,
            'commit_sha': snapshot.commit_sha, 'provider': report.provider, 'model': report.model, 'status': 'completed',
            'managed_execution_mode': managed_mode,
            'disclaimer': disclaimer,
            'input_truncated': report.input_truncated, 'snapshot_partial': bool(snapshot.skipped_count),
            'input_tokens': report.input_tokens,
            'output_tokens': report.output_tokens, 'cost_microusd': report.cost_microusd,
            'context_metadata': getattr(report, 'context_metadata', None),
            'created_at': report.created_at, **rendered}
    return result

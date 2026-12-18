"""One fixed, isolated PostgreSQL experiment. No network or grant issuance here.

A provider-count row reserves its entire slot on insertion, including generation.
Never recycle a slot on timeout, cancellation, expiry, invalidation or a cheap result.
"""
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import re

from sqlalchemy import select, text

from app.domain.models import (InvestigationExecutorApproval, InvestigationProviderTokenCount,
    InvestigationRealReport, InvestigationReportJob, InvestigationUsageReservation, now)
from app.evaluation.experiment_executor import canonical, digest, canonical_id
from app.modules.auth.session import utc
from app.modules.investigation.report_model import ModelError
from app.modules.investigation.usage_ledger import (
    MODEL, PRICING_POLICY, SYNTHETIC_INPUT_LIMIT, SYNTHETIC_OUTPUT_LIMIT, require_synthetic_budget,
    stress_reservation, upper_cost,
)

ORDER = ('exact_function', 'ambiguous', 'no_evidence')
PROPOSED_CEILING = 200_000  # microdollars. Never an authorization.
GENERATION_BOUND = upper_cost(SYNTHETIC_INPUT_LIMIT, SYNTHETIC_OUTPUT_LIMIT)


@dataclass(frozen=True)
class Slot:
    fixture_id: str
    job_id: str
    experiment_id: str
    generation_sha256: str
    count_sha256: str
    manifest_sha256: str


@dataclass(frozen=True)
class Scope:
    database: str
    tenant_id: int
    account_sha256: str
    project_sha256: str
    fee_policy: str
    count_bound: int
    ceiling: int
    slots: tuple[Slot, ...]


@dataclass(frozen=True)
class Release:
    """Separate review of the previous receipts and explicit release of one case."""
    scope: Scope
    current_job: str
    reviewed_receipts: tuple[str, ...]
    expires_at: datetime


def reviewed_release() -> Release | None:
    # No project terms or spending authorization. No env, API or CLI override.
    return None


def slot_bound(fee):
    if type(fee) is not int or fee < 0:
        raise ModelError('count_pricing_unverified')
    return stress_reservation(GENERATION_BOUND + fee, 2)


def batch_binding(scope, immutable_count):
    return digest(canonical({'version': 'managed-batch-v1', 'scope': asdict(scope),
                             'count': immutable_count}))


def completed_receipt(db, count):
    """Only completed, reconciled and consumed predecessors can be reviewed."""
    job = db.get(InvestigationReportJob, count.job_id)
    usage = db.scalar(select(InvestigationUsageReservation).where(
        InvestigationUsageReservation.job_id == count.job_id))
    report = db.scalar(select(InvestigationRealReport).where(
        InvestigationRealReport.report_job_id == count.job_id))
    approval = db.get(InvestigationExecutorApproval, count.generation_approval_id) if count.generation_approval_id else None
    if (count.status != 'consumed' or count.fee_state != 'known'
            or type(count.fee_accounted_microusd) is not int
            or not 0 <= count.fee_accounted_microusd <= count.fee_reserved_microusd
            or not job or job.status != 'completed' or job.attempts != 1
            or not approval or approval.state != 'consumed' or approval.mode != 'actual'
            or approval.tenant_id != count.tenant_id or approval.snapshot_id != count.snapshot_id
            or approval.provider != count.provider or approval.model != count.model
            or approval.source_commit != count.source_commit or approval.fixture_id != count.fixture_id
            or approval.job_id != job.id or approval.experiment_id != count.experiment_id
            or approval.request_sha256 != count.generation_sha256 or approval.manifest_sha256 != count.manifest_sha256
            or not usage or usage.state != 'known' or usage.mode != 'actual'
            or usage.experiment_id != count.experiment_id or usage.reserved_microusd != GENERATION_BOUND
            or usage.pricing_policy != PRICING_POLICY or usage.model != MODEL
            or usage.max_input_tokens != count.max_input_tokens or usage.max_output_tokens != count.max_output_tokens
            or not report or report.model != MODEL or report.provider != 'openai'
            or report.input_truncated or report.commit_sha != count.source_commit
            or any((item.tenant_id, item.repository_id, item.snapshot_id, item.investigation_id)
                   != (count.tenant_id, count.repository_id, count.snapshot_id, count.investigation_id)
                   for item in (job, usage, report))
            or type(usage.input_tokens) is not int or type(usage.output_tokens) is not int
            or report.input_tokens != count.input_tokens or report.input_tokens != usage.input_tokens
            or report.output_tokens != usage.output_tokens
            or not 0 <= usage.input_tokens <= SYNTHETIC_INPUT_LIMIT
            or not 0 <= usage.output_tokens <= SYNTHETIC_OUTPUT_LIMIT
            or usage.accounted_microusd != upper_cost(usage.input_tokens, usage.output_tokens)):
        raise ModelError('batch_stopped')
    return digest(canonical({'binding': count.binding_sha256, 'report': report.id, 'payload': report.payload,
        'count': count.id, 'approval': approval.id, 'reservation': usage.id, 'input': usage.input_tokens,
        'output': usage.output_tokens, 'accounted': usage.accounted_microusd, 'fee': count.fee_accounted_microusd}))


def lock_batch(db, current, *, registering=False):
    """Called under existing access/experiment locks, before count insert or a send.

    Transaction-scoped serialization plus a fresh READ COMMITTED snapshot prevents
    two distinct jobs accepting independently. This database is dedicated to one
    frozen batch. Any unrelated external count or changed roster stops the run.
    """
    from app.evaluation.token_counting import _provider_binding

    # A case release never overrides the independent, currently lower budget gate.
    require_synthetic_budget(current.fee_reserved_microusd)
    release = reviewed_release()
    if release is None:
        raise ModelError('batch_not_approved')
    from app.modules.investigation.usage_ledger import require_verified_actual_pricing
    from app.evaluation.execution_schema import require_execution_schema
    require_verified_actual_pricing()
    require_execution_schema(db.connection(), db.bind.url.database)
    scope = release.scope
    index = len(release.reviewed_receipts)
    check_time = now()
    if (not release.expires_at.tzinfo or not check_time < utc(release.expires_at) <= check_time + timedelta(minutes=30)
            or index >= len(ORDER) or tuple(s.fixture_id for s in scope.slots) != ORDER
            or any(len({getattr(s, field) for s in scope.slots}) != len(ORDER)
                   or not all(canonical_id(getattr(s, field)) for s in scope.slots)
                   for field in ('job_id', 'experiment_id'))
            or any(not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value)
                   for slot in scope.slots for value in (slot.count_sha256, slot.generation_sha256, slot.manifest_sha256))
            or current.job_id != release.current_job or scope.slots[index].job_id != current.job_id
            or db.bind.dialect.name != 'postgresql' or db.bind.url.database != scope.database
            or db.connection().get_isolation_level() != 'READ COMMITTED'):
        raise ModelError('batch_not_approved')
    if (type(scope.ceiling) is not int or not 0 < scope.ceiling <= PROPOSED_CEILING
            or len(ORDER) * slot_bound(scope.count_bound) > scope.ceiling):
        raise ModelError('budget_exhausted')

    if registering and utc(current.expires_at) > utc(release.expires_at):
        raise ModelError('batch_not_approved')
    # Non-blocking, global to this one-purpose DB. Do not hold across HTTP.
    if not db.scalar(text('SELECT pg_try_advisory_xact_lock(524246, 1)')):
        raise ModelError('batch_busy')
    rows = db.scalars(select(InvestigationProviderTokenCount).limit(4)
                      .execution_options(populate_existing=True)).all()
    by_job = {row.job_id: row for row in rows}
    if registering:
        if current.job_id in by_job:
            raise ModelError('count_approval_invalid')
        by_job[current.job_id] = current
    elif by_job.get(current.job_id) is not current:
        raise ModelError('batch_not_approved')
    if set(by_job) != {s.job_id for s in scope.slots[:index + 1]}:
        raise ModelError('batch_stopped')
    reserved = 0
    for position, slot in enumerate(scope.slots[:index + 1]):
        row = by_job[slot.job_id]
        if (row.tenant_id != scope.tenant_id or row.account_sha256 != scope.account_sha256
                or row.project_sha256 != scope.project_sha256 or row.fee_policy != scope.fee_policy
                or row.fee_reserved_microusd != scope.count_bound or row.pricing_policy != PRICING_POLICY
                or row.model != MODEL or row.max_input_tokens != SYNTHETIC_INPUT_LIMIT
                or row.max_output_tokens != SYNTHETIC_OUTPUT_LIMIT
                or slot != Slot(row.fixture_id, row.job_id, row.experiment_id, row.generation_sha256,
                                row.count_sha256, row.manifest_sha256)):
            raise ModelError('batch_not_approved')
        binding = batch_binding(scope, _provider_binding(row))
        if registering and position == index:
            row.binding_sha256 = binding
        elif binding != row.binding_sha256:
            raise ModelError('count_approval_invalid')
        reserved += slot_bound(row.fee_reserved_microusd)
        if position < index and completed_receipt(db, row) != release.reviewed_receipts[position]:
            raise ModelError('batch_stopped')
    if reserved > scope.ceiling:
        raise ModelError('budget_exhausted')
    return reserved

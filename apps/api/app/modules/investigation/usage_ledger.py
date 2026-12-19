"""Durable, lease-fenced reservations; amounts are integer millionths of a USD."""
from uuid import uuid4
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, func, select

from app.domain.models import (InvestigationExperiment, InvestigationProviderSelection,
    InvestigationProviderTokenCount, InvestigationReportJob, InvestigationUsageReservation, now)
from app.modules.auth.session import utc
from app.modules.investigation.report_model import ModelError

# Conservative GPT-5.6 Terra rates: published long-context 2x input / 1.5x output,
# 1.25x input cache writes, plus 10% regional uplift. No discount is assumed.
# Provider price changes or additional fees must be reviewed before any real experiment.
MODEL = 'gpt-5.6-terra'
GROQ_MODEL = 'openai/gpt-oss-120b'
GROQ_POLICY = 'groq-free-only-v1'
INPUT_WINDOW = 1_050_000
OUTPUT_LIMIT = 2048
SYNTHETIC_INPUT_LIMIT = 4096
SYNTHETIC_OUTPUT_LIMIT = 1024
SYNTHETIC_TOTAL_MICROUSD = 100_000
PRICING_POLICY = 'gpt-5.6-terra-2026-10-30-v1'
INPUT_RATE_TENTHS = 55
OUTPUT_RATE_TENTHS = 198


def upper_cost(input_tokens: int, output_tokens: int) -> int:
    return (input_tokens * INPUT_RATE_TENTHS + output_tokens * OUTPUT_RATE_TENTHS + 9) // 10


def stress_reservation(reservation_microusd: int, additional_uplifts: int) -> int:
    """Round a hypothetical 10%-per-uplift stress scenario up to a microdollar."""
    if (type(reservation_microusd) is not int or reservation_microusd < 0
            or type(additional_uplifts) is not int or not 0 <= additional_uplifts <= 2):
        raise ModelError('budget_unavailable')
    denominator = 10 ** additional_uplifts
    numerator = reservation_microusd * 11 ** additional_uplifts
    return (numerator + denominator - 1) // denominator


def require_stress_capacity(reservation_microusd: int, investigation_cap: int, experiment_cap: int):
    """Fail closed if the base reservation plus two hypothetical uplifts exceeds either cap."""
    if (type(investigation_cap) is not int or investigation_cap <= 0
            or type(experiment_cap) is not int or experiment_cap <= 0
            or stress_reservation(reservation_microusd, 2) > min(investigation_cap, experiment_cap)):
        raise ModelError('budget_exhausted')


def synthetic_batch_bound(count_fee_microusd):
    """Check the three-job envelope before disclosure. This calculation does not hold funds."""
    if type(count_fee_microusd) is not int or count_fee_microusd < 0:
        raise ModelError('count_pricing_unverified')
    generation = upper_cost(SYNTHETIC_INPUT_LIMIT, SYNTHETIC_OUTPUT_LIMIT)
    return 3 * stress_reservation(generation + count_fee_microusd, 2)


def require_synthetic_budget(count_fee_microusd):
    if synthetic_batch_bound(count_fee_microusd) > SYNTHETIC_TOTAL_MICROUSD:
        raise ModelError('budget_exhausted')


def require_verified_actual_pricing():
    """No project-specific billing evidence or verified reduced input bound exists yet.

    A CLI acknowledgement is not independent evidence. A future reviewed implementation
    must bind verified account pricing and an input-token upper bound to the exact request.
    """
    raise ModelError('pricing_unverified')


@dataclass(frozen=True)
class VerifiedCountFee:
    """Shape of independently reviewed fee terms; no such terms are configured yet."""
    policy: str
    bound_microusd: int
    account_sha256: str
    project_sha256: str
    model: str
    generation_policy: str
    valid_until: datetime


def require_verified_count_pricing():
    """No account-specific bound for a separately billed count call is established."""
    raise ModelError('count_pricing_unverified')


def experiment_is_eligible(exp, tenant_id, *, actual=False, groq=False):
    if groq:
        return bool(exp and exp.enabled and exp.tenant_id == tenant_id and exp.provider == 'groq'
            and exp.model == GROQ_MODEL and exp.mode in ('simulated', 'actual')
            and (not actual or exp.mode == 'actual')
            and exp.budget_microusd == exp.investigation_budget_microusd == 0
            and exp.max_requests == exp.max_concurrent == 1
            and exp.max_input_tokens == SYNTHETIC_INPUT_LIMIT and exp.max_output_tokens == SYNTHETIC_OUTPUT_LIMIT
            and exp.pricing_checked_at and exp.expires_at
            and now() - timedelta(hours=24) <= utc(exp.pricing_checked_at) <= now()
            and now() < utc(exp.expires_at) <= utc(exp.pricing_checked_at) + timedelta(hours=24))
    return bool(exp and exp.tenant_id == tenant_id and exp.enabled and exp.provider == 'openai'
        and exp.model == MODEL and (not actual or exp.mode == 'actual')
        and (exp.max_input_tokens == INPUT_WINDOW or (
            exp.max_input_tokens == SYNTHETIC_INPUT_LIMIT and exp.max_output_tokens == SYNTHETIC_OUTPUT_LIMIT
            and exp.max_requests == 1 and exp.max_concurrent == 1))
        and 1 <= exp.max_output_tokens <= OUTPUT_LIMIT
        and 1 <= exp.max_concurrent <= 20 and 1 <= exp.max_requests <= 1000
        and exp.pricing_checked_at and exp.expires_at
        and now() - timedelta(hours=24) <= utc(exp.pricing_checked_at) <= now()
        and now() < utc(exp.expires_at) <= utc(exp.pricing_checked_at) + timedelta(hours=24))


def _locked_job(db, job_id, lease):
    job = db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.id == job_id).with_for_update())
    if (not job or job.status != 'running' or job.lease_token != lease or not job.lease_expires_at
            or utc(job.lease_expires_at) <= now()):
        raise ModelError('stale_worker')
    return job


def _usage_totals(db, experiment_id, investigation_id):
    row = InvestigationUsageReservation
    charge = case((row.state == 'known', func.coalesce(row.accounted_microusd, row.reserved_microusd)),
                  else_=row.reserved_microusd)
    total, per_job, active, request_count = db.execute(select(func.coalesce(func.sum(charge), 0),
        func.coalesce(func.sum(case((row.investigation_id == investigation_id, charge), else_=0)), 0),
        func.coalesce(func.sum(case((row.state.in_(('reserved', 'sent', 'uncertain')), 1), else_=0)), 0),
        func.count(row.id))
        .where(row.experiment_id == experiment_id)).one()
    count = InvestigationProviderTokenCount
    fee = case((count.fee_state == 'known', count.fee_accounted_microusd), else_=count.fee_reserved_microusd)
    count_total, count_per_job = db.execute(select(func.coalesce(func.sum(fee), 0),
        func.coalesce(func.sum(case((count.investigation_id == investigation_id, fee), else_=0)), 0))
        .where(count.experiment_id == experiment_id)).one()
    # Count calls have a separate one-use authorization, but spend against the same caps.
    # In-flight or uncertain fees remain fully reserved, including invalidated operations.
    return total + count_total, per_job + count_per_job, active, request_count


def _reservation_terms(exp, groq):
    if groq:
        return GROQ_MODEL, GROQ_POLICY, 0, 0, 0
    return MODEL, PRICING_POLICY, INPUT_RATE_TENTHS, OUTPUT_RATE_TENTHS, upper_cost(
        exp.max_input_tokens, exp.max_output_tokens)


def reserve(factory, job_id, lease, *, groq=False):
    """Lock job then experiment. One reservation per job; never retry a sent request."""
    with factory.begin() as db:
        job = _locked_job(db, job_id, lease)
        selection = db.get(InvestigationProviderSelection, job.id)
        if not selection or selection.tenant_id != job.tenant_id or selection.repository_id != job.repository_id:
            raise ModelError('model_not_enabled')
        exp = db.scalar(select(InvestigationExperiment).where(
            InvestigationExperiment.id == selection.experiment_id).with_for_update())
        if not experiment_is_eligible(exp, job.tenant_id, groq=groq):
            raise ModelError('budget_unavailable')
        if exp.mode == 'actual':
            if db.bind.dialect.name != 'postgresql':
                raise ModelError('budget_unavailable')
            if not groq and exp.max_input_tokens != INPUT_WINDOW:
                # A simulated count must never unlock a reduced live reservation.
                require_verified_actual_pricing()
        existing = db.scalar(select(InvestigationUsageReservation).where(
            InvestigationUsageReservation.job_id == job.id).with_for_update())
        if existing:
            if existing.state != 'reserved' or existing.experiment_id != exp.id:
                raise ModelError('model_billing_unknown')
            # A new valid lease may take over a reservation that was never marked sent.
            existing.lease_token, existing.updated_at = lease, now()
            return existing.id, existing.max_output_tokens, existing.mode
        model, policy, input_rate, output_rate, amount = _reservation_terms(exp, groq)
        total, per_job, active, request_count = _usage_totals(db, exp.id, job.investigation_id)
        if (total + amount > exp.budget_microusd
                or per_job + amount > exp.investigation_budget_microusd
                or active >= exp.max_concurrent or request_count >= exp.max_requests):
            raise ModelError('budget_exhausted')
        reservation = InvestigationUsageReservation(id=str(uuid4()), job_id=job.id, experiment_id=exp.id,
            tenant_id=job.tenant_id, repository_id=job.repository_id, investigation_id=job.investigation_id,
            snapshot_id=job.snapshot_id, lease_token=lease, state='reserved', mode=exp.mode,
            reserved_microusd=amount, max_input_tokens=exp.max_input_tokens, max_output_tokens=exp.max_output_tokens,
            model=model, pricing_policy=policy, input_rate_tenths=input_rate,
            output_rate_tenths=output_rate)
        db.add(reservation)
        db.flush()
        return reservation.id, reservation.max_output_tokens, reservation.mode


def mark_sent(factory, job_id, lease, reservation_id, *, before_mark=None, before_selection=None, groq=False):
    with factory.begin() as db:
        job = _locked_job(db, job_id, lease)
        if before_selection is not None:
            # Access locks must precede experiment and reservation locks.
            before_selection(db, job)
        selection = db.get(InvestigationProviderSelection, job_id)
        if not selection:
            raise ModelError('model_not_enabled')
        exp = db.scalar(select(InvestigationExperiment).where(
            InvestigationExperiment.id == selection.experiment_id).with_for_update())
        row = db.scalar(select(InvestigationUsageReservation).where(
            InvestigationUsageReservation.id == reservation_id).with_for_update())
        if groq and (before_mark is None or before_selection is None):
            raise ModelError('approval_invalid')
        if (not experiment_is_eligible(exp, job.tenant_id, groq=groq) or not row or row.job_id != job.id
                or row.experiment_id != exp.id or row.lease_token != lease or row.state != 'reserved'
                or row.mode != exp.mode or row.max_output_tokens != exp.max_output_tokens
                or row.max_input_tokens != exp.max_input_tokens
                or (row.model, row.pricing_policy, row.input_rate_tenths, row.output_rate_tenths,
                    row.reserved_microusd) != _reservation_terms(exp, groq)):
            raise ModelError('budget_unavailable')
        total, per_job, active, request_count = _usage_totals(db, exp.id, job.investigation_id)
        if (total > exp.budget_microusd or per_job > exp.investigation_budget_microusd
                or active > exp.max_concurrent or request_count > exp.max_requests):
            raise ModelError('budget_exhausted')
        if before_mark is not None:
            # Approval consumption and the send marker commit together under the same locks.
            before_mark(db, job, exp, row)
        row.state, row.updated_at = 'sent', now()
        return row.max_output_tokens, row.mode, row.experiment_id


def finish(factory, reservation_id, input_tokens=None, output_tokens=None):
    """Unknown usage stays fully reserved forever until an explicit manual reconciliation."""
    with factory.begin() as db:
        row = db.scalar(select(InvestigationUsageReservation).where(
            InvestigationUsageReservation.id == reservation_id).with_for_update())
        if not row or row.state != 'sent':
            return False
        valid = (type(input_tokens) is int and 0 <= input_tokens <= row.max_input_tokens
                 and type(output_tokens) is int and 0 <= output_tokens <= row.max_output_tokens)
        if valid:
            row.state = 'known'
            row.input_tokens, row.output_tokens = input_tokens, output_tokens
            row.accounted_microusd = (input_tokens * row.input_rate_tenths
                                     + output_tokens * row.output_rate_tenths + 9) // 10
        else:
            row.state = 'uncertain'
        row.updated_at = now()
        return valid

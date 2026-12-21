"""Operator-only release of held synthetic Groq jobs. No client-accessible grant endpoint."""
from datetime import datetime, timedelta
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from sqlalchemy import select, text

from app.core.config import get_settings
from app.domain.models import (InvestigationExecutorApproval, InvestigationExperiment,
    InvestigationProviderSelection, InvestigationReportOutbox, InvestigationUsageReservation, now)
from app.evaluation.execution_schema import require_execution_schema
from app.evaluation.experiment_executor import canonical, digest, isolated_port, prepare_review
from app.evaluation.token_counting import _lock_access
from app.modules.auth.session import utc
from app.modules.investigation.groq_provider import ROOT, groq_disclosure, worker_secret
from app.modules.investigation.report_model import ModelError
from app.modules.investigation.usage_ledger import GROQ_MODEL, experiment_is_eligible, mark_sent


def _check_target(factory, db):
    if not isolated_port(factory):
        raise ModelError('approval_invalid')
    identity = db.execute(text("SELECT current_user, shobj_description(oid, 'pg_database') "
                               "FROM pg_database WHERE datname = current_database()")).one()
    if tuple(identity) != ('repopilot_fixture', 'repopilot-phase2d-suite-v1'):
        raise ModelError('approval_invalid')
    require_execution_schema(db.connection(), db.bind.url.database)


def _check_config(exp, tenant_id, simulated):
    settings = get_settings()
    if (not experiment_is_eligible(exp, tenant_id, groq=True)
            or exp.mode != ('simulated' if simulated else 'actual')
            or settings.app_env != 'test' or settings.investigation_provider != 'groq'
            or settings.investigation_experiment_id != exp.id or settings.investigation_real_enabled == simulated
            or settings.investigation_count_external_enabled or settings.investigation_paid_background_enabled):
        raise ModelError('model_not_enabled')


def _private_record():
    """Read a bounded operator-reviewed file. Never load the key into the API or review manifest."""
    try:
        path = Path(os.environ.get('REPOPILOT_GROQ_REVIEW', ''))
        if not path.is_absolute() or path.resolve().is_relative_to(ROOT):
            raise ValueError()
        parent = path.parent.stat()
        if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
            raise ValueError()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
                raise ValueError()
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError()
        record = json.loads(raw)
        if not isinstance(record, dict) or canonical(record) != raw:
            raise ValueError()
        return record
    except (ValueError, OSError, RecursionError):
        raise ModelError('approval_invalid') from None


def _binding(db, job, review, expiry, simulated, *, sending=False):
    """The operator confirms hashes of independent terms, token proof and one-shot approval.

    These attestations must be independently reviewed. A key, a token estimate or a
    rate-limit header cannot establish free entitlement or a pre-send token bound.
    """
    key = None
    grant = None
    if not simulated:
        grant = _private_record()
        expected = dict(version='groq-free-grant-v1', database=db.bind.url.database,
                        tenant_id=job.tenant_id, user_id=job.user_id, mode='actual',
                        job_id=job.id, manifest_sha256=digest(canonical(review)), expires_at=utc(expiry).isoformat(),
                        free_only=True, paid_fallback=False, max_charge_microusd=0,
                        disclosure_approved=True, calls=1, retries=0)
        proofs = ('project_sha256', 'free_terms_sha256', 'privacy_review_sha256',
                  'input_bound_proof_sha256', 'approval_sha256', 'key_sha256')
        if (review['fixture_id'] != 'exact_function' or set(grant) != set(expected) | set(proofs) | {'input_upper_bound'}
                or canonical({k: grant[k] for k in expected}) != canonical(expected)
                or any(type(grant[k]) is not str or not re.fullmatch('[0-9a-f]{64}', grant[k]) for k in proofs)
                or type(grant['input_upper_bound']) is not int or not 1 <= grant['input_upper_bound'] <= 4096):
            raise ModelError('approval_invalid')
        if sending:
            key = worker_secret()
            if not compare_digest(grant['key_sha256'], digest(key.get_secret_value().encode())):
                raise ModelError('approval_invalid')
    binding = digest(canonical(dict(review=review, grant=grant, mode='simulated' if simulated else 'actual',
                                    tenant=job.tenant_id, user=job.user_id, expires_at=utc(expiry).isoformat())))
    return binding, key, digest(canonical(grant)) if grant else None


def release_groq(factory, *, job_id, experiment_id, tenant_id, request_sha256, manifest_sha256,
                 expires_at: datetime, simulated: bool, approved_grant_sha256=None):
    """A privileged operator must confirm the exact private review. Never called by a worker."""
    if type(simulated) is not bool or not expires_at.tzinfo or not now() < utc(expires_at) <= now() + timedelta(minutes=30):
        raise ModelError('approval_invalid')
    with factory.begin() as db:
        _check_target(factory, db)
        job, session = _lock_access(db, job_id, tenant_id)
        exp = db.scalar(select(InvestigationExperiment).where(InvestigationExperiment.id == experiment_id).with_for_update())
        _check_config(exp, tenant_id, simulated)
        if (job.status != 'held' or job.controlled_selection or job.attempts
                or utc(expires_at) > min(utc(exp.expires_at), utc(session.expires_at))
                or db.get(InvestigationReportOutbox, job_id)
                or db.scalar(select(InvestigationExecutorApproval.id).where(
                    InvestigationExecutorApproval.experiment_id == experiment_id))
                or db.scalar(select(InvestigationUsageReservation.id).where(
                    InvestigationUsageReservation.experiment_id == experiment_id))):
            raise ModelError('approval_invalid')
        _, review = prepare_review(factory, ROOT, job_id=job_id, experiment_id=experiment_id,
                                   session=db, expected_status='held', groq=True)
        binding, _, grant_sha = _binding(db, job, review, expires_at, simulated)
        if (review['request_sha256'] != request_sha256 or digest(canonical(review)) != manifest_sha256
                or approved_grant_sha256 != grant_sha):
            raise ModelError('approval_invalid')
        approval = InvestigationExecutorApproval(id=str(uuid4()), job_id=job.id, experiment_id=exp.id,
            tenant_id=tenant_id, snapshot_id=job.snapshot_id, source_commit=review['source_commit'],
            fixture_id=review['fixture_id'], mode=exp.mode, provider='groq', model=GROQ_MODEL,
            request_sha256=request_sha256, manifest_sha256=binding, state='ready', expires_at=expires_at)
        db.add(approval)
        job.status, job.updated_at = 'queued', now()
        db.add(InvestigationReportOutbox(job_id=job.id, repository_id=job.repository_id, tenant_id=tenant_id))
        return approval.id


def consume_for_send(factory, job_id, lease, reservation_id, request, *, simulated):
    """Rebuild the actual worker input and consume under the existing lease/send transaction."""
    key = None
    body = None

    def access(db, job):
        _check_target(factory, db)
        _lock_access(db, job.id, job.tenant_id)

    def consume(db, job, exp, reservation):
        nonlocal key, body
        _check_config(exp, job.tenant_id, simulated)
        approval = db.scalar(select(InvestigationExecutorApproval).where(
            InvestigationExecutorApproval.job_id == job.id).with_for_update())
        if (not approval or approval.state != 'ready' or approval.consumed_at is not None
                or approval.experiment_id != exp.id or approval.mode != exp.mode
                or approval.provider != 'groq' or approval.model != GROQ_MODEL
                or approval.tenant_id != job.tenant_id or approval.snapshot_id != job.snapshot_id
                or job.attempts != 1 or job.controlled_selection or reservation.reserved_microusd != 0
                or db.get(InvestigationProviderSelection, job.id).experiment_id != exp.id):
            raise ModelError('approval_invalid')
        ids = dict(job_id=job.id, experiment_id=exp.id)
        payload, review = groq_disclosure(ROOT, request, **ids)
        current, locked = prepare_review(factory, ROOT, session=db, expected_status='running', groq=True, **ids)
        binding, key, _ = _binding(db, job, locked, approval.expires_at, simulated, sending=True)
        if (current != payload or {**review, 'evidence_binding': locked['evidence_binding']} != locked or approval.request_sha256 != review['request_sha256']
                or approval.manifest_sha256 != binding or approval.fixture_id != review['fixture_id']
                or approval.source_commit != review['source_commit']
                or not now() < utc(approval.expires_at) <= utc(exp.expires_at)):
            raise ModelError('approval_invalid')
        body = canonical(payload)
        approval.state, approval.consumed_at = 'consumed', now()

    mark_sent(factory, job_id, lease, reservation_id, before_selection=access, before_mark=consume, groq=True)
    if body is None or (key is None) != simulated:
        raise ModelError('approval_invalid')
    return body, key

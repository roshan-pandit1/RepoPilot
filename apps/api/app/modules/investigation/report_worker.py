"""Lease-fenced report task; no DB transaction spans model execution."""
from dataclasses import asdict
from datetime import timedelta
from uuid import uuid4

from billiard.exceptions import SoftTimeLimitExceeded
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from urllib.parse import unquote, urlsplit

from app.core.config import get_settings
from app.core.index_logging import index_event
from app.domain.models import (AuthSession, CodeSnapshot, Installation, InvestigationControlledReportApproval, InvestigationExperiment, InvestigationJob, InvestigationReport,
    InvestigationProviderSelection, InvestigationRealReport, InvestigationReportJob,
    InvestigationReportOutbox, Membership, Repository, User, now)
from app.infra.database import get_session_factory
from app.modules.auth.session import Principal, cipher, utc
from app.modules.github.client import GitHubFailure, HttpGitHubClient, get_github_client
from app.modules.github.enrollment import visible_github_repositories
from app.modules.github.guards import installation_guard, repository_guard
from app.modules.github.issue_context import IssueData, build_context
from app.modules.github.issue_context_client import IssueContextClient
from app.modules.investigation.report_model import (ModelError, ModelTimeout, ModelUnavailable, build_package, execute_model,
                                                    get_investigation_model)
from app.modules.investigation.reporting import evidence_inputs, render_report_payload
from app.modules.investigation.retrieval import InvalidEvidence, SnapshotUnavailable, readable_snapshot


class ReportTransientError(Exception):
    """Only a sanitized error code may leave the worker."""


def process_report(job_id: str, factory=None, github=None, model=None):
    factory = factory or get_session_factory()
    lease = str(uuid4())

    def terminal(db, task, state, code):
        task.status, task.error_code, task.updated_at = state, code, now()
        task.completed_at = None if state == 'queued' else now()
        task.lease_token, task.lease_expires_at = None, None
        if state != 'queued':
            outbox = db.get(InvestigationReportOutbox, task.id)
            if outbox:
                outbox.status = 'processed'

    with factory.begin() as db:
        task = db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.id == job_id).with_for_update())
        if not task or task.status not in ('queued', 'running'):
            return
        if task.status == 'running' and task.lease_expires_at and utc(task.lease_expires_at) > now():
            return
        if task.attempts >= 5:
            terminal(db, task, 'failed', 'attempts_exhausted')
            return
        session = db.scalar(select(AuthSession).where(AuthSession.id_hash == task.session_hash).with_for_update())
        if (not session or session.revoked_at is not None or utc(session.expires_at) <= now()
                or session.user_id != task.user_id or session.tenant_id != task.tenant_id
                or not db.get(Membership, (task.tenant_id, task.user_id))):
            terminal(db, task, 'cancelled', 'session_unavailable')
            return
        user = db.get(User, task.user_id)
        repo = db.get(Repository, task.repository_id)
        installation = db.get(Installation, repo.installation_id) if repo else None
        parent = db.get(InvestigationJob, task.investigation_id)
        snapshot = db.get(CodeSnapshot, task.snapshot_id)
        if (parent and parent.issue_origin_repository_id is not None) or (snapshot and snapshot.inventory_coverage == 'PARTIAL_INVENTORY'):
            terminal(db, task, 'failed', 'scoped_inference_approval_required')
            return
        if (not user or not repo or not repo.enabled or repo.tenant_id != task.tenant_id
                or not installation or not installation.active or installation.tenant_id != task.tenant_id
                or not parent or parent.user_id != task.user_id or parent.tenant_id != task.tenant_id
                or parent.repository_id != repo.id or parent.status != 'completed' or parent.operation != 'code_evidence'
                or parent.snapshot_id != task.snapshot_id or parent.source_repository_name != repo.full_name
                or not snapshot or not snapshot.published or snapshot.repository_id != repo.id
                or snapshot.tenant_id != task.tenant_id or snapshot.commit_sha != parent.snapshot_commit_sha):
            terminal(db, task, 'cancelled', 'evidence_unavailable')
            return
        try:
            token = cipher().decrypt(session.github_token_ciphertext.encode()).decode()
        except (InvalidToken, UnicodeError, ValueError):
            terminal(db, task, 'failed', 'invalid_session')
            return
        identity = Principal(user.id, task.tenant_id, user.github_user_id, token, session.id_hash)
        repo_id, repo_name, installation_id = repo.id, repo.full_name, installation.id
        parent_id, snapshot_id, commit = parent.id, snapshot.id, snapshot.commit_sha
        selection = db.get(InvestigationProviderSelection, task.id)
        controlled_approval = db.get(InvestigationControlledReportApproval, task.id)
        controlled_selected = task.controlled_selection
        controlled_identity = controlled_approval.identity if controlled_approval else None
        if (controlled_selected != bool(controlled_approval)
                or controlled_approval and (selection or controlled_approval.tenant_id != task.tenant_id
                or controlled_approval.repository_id != task.repository_id or controlled_approval.user_id != task.user_id
                or controlled_approval.session_hash != task.session_hash)):
            terminal(db, task, 'failed', 'model_not_enabled')
            return
        real_selected = bool(selection)
        if selection and (selection.tenant_id != task.tenant_id or selection.repository_id != task.repository_id):
            terminal(db, task, 'failed', 'model_not_enabled')
            return
        experiment = db.get(InvestigationExperiment, selection.experiment_id) if selection else None
        experiment_id = selection.experiment_id if selection else None
        experiment_mode = experiment.mode if experiment else None
        groq_selected = bool(experiment and experiment.provider == 'groq')
        if groq_selected:
            from app.domain.models import InvestigationExecutorApproval
            from app.evaluation.experiment_executor import (
                SYNTHETIC_COMMIT, SYNTHETIC_REPORT_CASES, SYNTHETIC_REPORT_REPOSITORY, SyntheticGitHub)
            from app.modules.investigation.groq_provider import ROOT
            settings = get_settings()
            approval = db.scalar(select(InvestigationExecutorApproval).where(
                InvestigationExecutorApproval.job_id == task.id))
            if (settings.app_env != 'test' or settings.investigation_provider != 'groq'
                    or settings.investigation_experiment_id != experiment_id
                    or not approval or approval.provider != 'groq' or approval.mode != experiment_mode
                    or approval.state != 'ready' or utc(approval.expires_at) <= now()
                    or approval.experiment_id != experiment_id or approval.fixture_id not in SYNTHETIC_REPORT_CASES
                    or approval.snapshot_id != snapshot.id or approval.tenant_id != task.tenant_id
                    or (repo_id, repo_name, installation_id, identity.github_id, commit)
                    != (902, SYNTHETIC_REPORT_REPOSITORY, 901, 77, SYNTHETIC_COMMIT)
                    or isinstance(github, HttpGitHubClient)
                    or (experiment_mode == 'actual' and github is not None)):
                terminal(db, task, 'failed', 'approval_invalid')
                return
            if github is None:
                github = SyntheticGitHub(ROOT, settings.github_app_id, fixture_id=approval.fixture_id)
        issue_id, issue_number, updated = parent.issue_id, parent.issue_number, utc(parent.issue_updated_at)
        task.attempts += 1
        task.status, task.lease_token = 'running', lease
        task.started_at = task.started_at or now()
        task.updated_at, task.lease_expires_at = now(), now() + timedelta(seconds=240)
        if controlled_selected:
            from types import SimpleNamespace
            controlled_task = SimpleNamespace(id=task.id, user_id=task.user_id, tenant_id=task.tenant_id,
                repository_id=task.repository_id, session_hash=task.session_hash, investigation_id=task.investigation_id,
                snapshot_id=task.snapshot_id, lease_token=lease)
    index_event('report_job_claimed', job_id=job_id, repository_id=repo_id, snapshot_id=snapshot_id)

    def fail(state, code):
        with factory.begin() as db:
            task = db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.id == job_id).with_for_update())
            if (task and task.status == 'running' and task.lease_token == lease
                    and task.lease_expires_at and utc(task.lease_expires_at) > now()):
                if state == 'queued' and task.attempts >= 5:
                    state, code = 'failed', 'attempts_exhausted'
                terminal(db, task, state, code)

    def transient(code):
        # Groq is one-shot even when delivery or the provider outcome is uncertain.
        fail('failed' if groq_selected else 'queued', code)
        if not groq_selected:
            raise ReportTransientError(code) from None

    if github is None:
        github = get_github_client()
    source = IssueContextClient(get_settings().issue_context_max_requests) if type(github) is HttpGitHubClient else github

    def check_remote():
        allowed = visible_github_repositories(identity, source, installation_id)
        return any(item['id'] == repo_id and item['full_name'] == repo_name for item in allowed)

    def check_local(db, *, lock_snapshot=False):
        session = db.get(AuthSession, identity.session_hash)
        repo = db.get(Repository, repo_id)
        installation = db.get(Installation, installation_id)
        parent = db.get(InvestigationJob, parent_id)
        snapshot = db.get(CodeSnapshot, snapshot_id)
        if (not session or session.revoked_at is not None or utc(session.expires_at) <= now()
                or session.user_id != identity.user_id or session.tenant_id != identity.tenant_id
                or not db.get(Membership, (identity.tenant_id, identity.user_id))
                or not installation or not installation.active or installation.tenant_id != identity.tenant_id
                or not repo or not repo.enabled or repo.tenant_id != identity.tenant_id
                or repo.installation_id != installation_id or repo.full_name != repo_name
                or not parent or parent.status != 'completed' or parent.operation != 'code_evidence'
                or parent.user_id != identity.user_id or parent.tenant_id != identity.tenant_id
                or parent.repository_id != repo_id or parent.snapshot_id != snapshot_id
                or parent.issue_origin_repository_id is not None
                or parent.snapshot_commit_sha != commit or parent.source_repository_name != repo_name
                or parent.issue_id != issue_id or parent.issue_number != issue_number
                or utc(parent.issue_updated_at) != updated
                or not snapshot or not snapshot.published or snapshot.inventory_coverage == 'PARTIAL_INVENTORY'
                or snapshot.tenant_id != identity.tenant_id
                or snapshot.repository_id != repo_id or snapshot.commit_sha != commit):
            raise ModelError('authorization_revoked')
        try:
            snapshot = readable_snapshot(db, parent, lock=lock_snapshot)
        except (InvalidEvidence, SnapshotUnavailable):
            raise ModelError('evidence_unavailable') from None
        return parent, snapshot

    try:
        if groq_selected:
            from app.modules.investigation.groq_provider import GroqInvestigationModel
            settings = get_settings()
            if (settings.app_env != 'test' or settings.investigation_provider != 'groq'
                    or settings.investigation_experiment_id != experiment_id
                    or settings.investigation_paid_background_enabled
                    or settings.investigation_real_enabled != (experiment_mode == 'actual')
                    or experiment_mode == 'actual' and model is not None):
                raise ModelError('model_not_enabled')
            if model is None and experiment_mode == 'actual':
                model = GroqInvestigationModel()
            if type(model) is not GroqInvestigationModel:
                raise ModelError('model_not_enabled')
        elif real_selected:
            from app.modules.investigation.openai_provider import OpenAIInvestigationModel
            from app.evaluation.experiment_executor import ApprovedLiveModel
            from app.modules.investigation.reporting_config import real_executor_enabled
            settings = get_settings()
            if experiment_mode == 'actual' and (type(model) is not ApprovedLiveModel
                    or not real_executor_enabled(settings) or settings.investigation_experiment_id != experiment_id):
                raise ModelError('model_not_enabled')
            if model is None:
                raise ModelError('model_not_enabled')
            if not isinstance(model, OpenAIInvestigationModel):
                raise ModelError('model_not_enabled')
        elif not controlled_selected:
            model = model or get_investigation_model()
        elif model is not None:
            raise ModelError('model_not_enabled')
        if not check_remote():
            fail('cancelled', 'repository_unavailable')
            return
        raw = source.issue(identity.token, repo_name, issue_number)
        if not isinstance(raw, dict) or 'pull_request' in raw:
            raise ModelError('issue_unavailable')
        try:
            issue = IssueData.model_validate(raw)
        except ValidationError:
            raise ModelError('issue_unavailable') from None
        if issue.id != issue_id or issue.number != issue_number or utc(issue.updated_at) != updated:
            raise ModelError('issue_changed')
        comments = source.issue_comments(identity.token, repo_name, issue_number, get_settings().issue_context_comment_count)
        context = build_context(raw, comments, repo_id, repo_name, issue_number, get_settings())
        if not check_remote():
            fail('cancelled', 'repository_unavailable')
            return
        # This read-only transaction closes before any model work.
        with factory() as db:
            parent, snapshot = check_local(db)
            evidence = evidence_inputs(db, parent, snapshot)
            evidence_state = [(row['chunk_id'], row['path'], row['symbol'], row['start_line'], row['end_line'], row['citation'], row['fingerprint'])
                              for row in evidence]
            package = build_package(investigation_id=parent_id, repository_id=repo_id, issue_id=issue_id,
                issue_number=issue_number, context=context, snapshot_id=snapshot_id, commit_sha=commit,
                evidence=evidence, repository_name=repo_name)
        # Reject known runtime credentials wherever they appear in the projection.
        # This does not detect arbitrary, unknown secrets embedded in public content.
        def contains_identifier(value, secret):
            if isinstance(value, str):
                return secret in value
            if isinstance(value, dict):
                return any(contains_identifier(item, secret) for item in value.values())
            if isinstance(value, (list, tuple)):
                return any(contains_identifier(item, secret) for item in value)
            return False
        projected = asdict(package)
        settings = get_settings()
        runtime_secrets = [getattr(settings, name).get_secret_value()
                           for name in type(settings).model_fields
                           if isinstance(getattr(settings, name), SecretStr)]
        try:
            runtime_secrets.extend([make_url(settings.database_url).password,
                                    unquote(urlsplit(settings.redis_url).password or '')])
        except (TypeError, ValueError):
            raise ModelError('sensitive_input') from None
        if any(secret and contains_identifier(projected, secret)
               for secret in (identity.token, identity.session_hash, *runtime_secrets)):
            raise ModelError('sensitive_input')
        if not check_remote():
            fail('cancelled', 'repository_unavailable')
            return
        with factory() as db:
            parent, snapshot = check_local(db)
            current = evidence_inputs(db, parent, snapshot)
            current_state = [(row['chunk_id'], row['path'], row['symbol'], row['start_line'], row['end_line'],
                              row['citation'], row['fingerprint']) for row in current]
            if current_state != evidence_state:
                raise ModelError('evidence_unavailable')
        if controlled_selected:
            from app.modules.investigation.controlled_report import worker_model
            from app.modules.investigation.ollama_report_provider import _payload, fit_local_context
            from app.modules.investigation.report_model import model_request
            from app.core.report_profiles import profile_for
            if not isinstance(controlled_identity, dict):
                raise ModelError('model_not_enabled')
            try:
                selected_profile = profile_for(controlled_identity.get('model', ''))
            except ValueError:
                raise ModelError('model_not_enabled') from None
            if controlled_identity.get('model_sha256') != selected_profile.manifest:
                raise ModelError('model_not_enabled')
            fitted, _, _ = fit_local_context(model_request(package), model=selected_profile.model)
            frozen_request, _ = _payload(fitted, selected_profile.model)
            model = worker_model(settings, factory, controlled_task, controlled_identity, frozen_request)
        try:
            if real_selected:
                from app.modules.investigation.openai_provider import execute_budgeted_model
                draft, usage = execute_budgeted_model(model, package, factory, job_id, lease)
            else:
                draft, usage = execute_model(model, package)
            if any(secret and contains_identifier(draft, secret)
                   for secret in (identity.token, identity.session_hash, *runtime_secrets)):
                raise ModelError('model_output_unsafe')
            # Revalidate citation rendering and total report size before any publication.
            render_report_payload(draft, parent=parent, evidence=evidence)
        except (ModelError, SoftTimeLimitExceeded):
            raise
        except Exception:
            raise ModelUnavailable('model_unavailable') from None
        latest_raw = source.issue(identity.token, repo_name, issue_number)
        if not isinstance(latest_raw, dict) or 'pull_request' in latest_raw:
            raise ModelError('issue_unavailable')
        try:
            latest = IssueData.model_validate(latest_raw)
        except ValidationError:
            raise ModelError('issue_unavailable') from None
        if latest.id != issue_id or latest.number != issue_number or utc(latest.updated_at) != updated:
            raise ModelError('issue_changed')
        if not check_remote():
            fail('cancelled', 'repository_unavailable')
            return
    except GitHubFailure as exc:
        if str(exc) == 'github_not_found':
            fail('cancelled', 'issue_unavailable')
            return
        return transient('github_verification_unavailable')
    except HTTPException as exc:
        if exc.status_code in (403, 404):
            fail('cancelled', 'repository_unavailable')
            return
        if exc.status_code == 502:
            fail('failed', 'issue_unavailable')
            return
        return transient('github_verification_unavailable')
    except ModelUnavailable:
        return transient('model_unavailable')
    except ModelTimeout:
        return transient('model_timeout')
    except ModelError as exc:
        code = str(exc)
        if code in {'authorization_revoked', 'count_access_denied', 'issue_unavailable', 'issue_changed', 'evidence_unavailable'}:
            fail('cancelled', code)
        else:
            fail('failed', code if code in {'model_output_invalid', 'model_output_too_large',
                'model_output_unsafe', 'model_evidence_invalid', 'model_not_enabled',
                'model_usage_invalid', 'model_input_invalid', 'context_limit', 'sensitive_input',
                'model_billing_unknown', 'model_refused', 'model_incomplete',
                'budget_exhausted', 'budget_unavailable', 'pricing_unverified', 'stale_worker',
                'count_approval_invalid', 'count_limit_exceeded', 'count_pricing_unverified',
                'approval_invalid', 'count_not_enabled', 'count_state_unavailable', 'count_billing_unknown'} else 'model_failed')
        return
    except SoftTimeLimitExceeded:
        return transient('worker_timeout')
    except OperationalError:
        return transient('database_temporarily_unavailable')

    with factory.begin() as db:
        task = db.scalar(select(InvestigationReportJob).where(InvestigationReportJob.id == job_id).with_for_update())
        if (not task or task.status != 'running' or task.lease_token != lease or not task.lease_expires_at
                or utc(task.lease_expires_at) <= now()):
            return
        if controlled_selected:
            # Keep the report-job lock before the approval and existing session/
            # installation/repository locks. A deleted, changed or expired
            # approval cannot release a result after the transport returns.
            approval = db.scalar(select(InvestigationControlledReportApproval).where(
                InvestigationControlledReportApproval.job_id == job_id).with_for_update())
            if (not task.controlled_selection or not approval
                    or approval.tenant_id != task.tenant_id or approval.repository_id != task.repository_id
                    or approval.user_id != task.user_id or approval.session_hash != task.session_hash
                    or approval.identity != controlled_identity
                    or approval.request_sha256 != controlled_identity.get('request_sha256')
                    or utc(approval.expires_at) <= now()):
                terminal(db, task, 'cancelled', 'authorization_revoked')
                return
        session = db.scalar(select(AuthSession).where(AuthSession.id_hash == task.session_hash).with_for_update())
        ig = installation_guard(db, installation_id)
        installation = db.scalar(select(Installation).where(Installation.id == installation_id).with_for_update())
        rg = repository_guard(db, installation_id, repo_id)
        repo = db.scalar(select(Repository).where(Repository.id == repo_id).with_for_update())
        snapshot = db.scalar(select(CodeSnapshot).where(CodeSnapshot.id == snapshot_id,
            CodeSnapshot.repository_id == repo_id, CodeSnapshot.tenant_id == identity.tenant_id,
            CodeSnapshot.commit_sha == commit, CodeSnapshot.published.is_(True)).with_for_update())
        if (not session or session.revoked_at is not None or utc(session.expires_at) <= now()
                or session.user_id != identity.user_id or session.tenant_id != identity.tenant_id
                or not db.get(Membership, (identity.tenant_id, identity.user_id)) or ig.revoked or rg.revoked
                or not installation or not installation.active or installation.tenant_id != identity.tenant_id
                or not repo or not repo.enabled or repo.tenant_id != identity.tenant_id
                or repo.full_name != repo_name or repo.installation_id != installation_id or not snapshot):
            terminal(db, task, 'cancelled', 'authorization_revoked')
            return
        try:
            parent, snapshot = check_local(db, lock_snapshot=True)
            current = evidence_inputs(db, parent, snapshot)
            current_state = [(row['chunk_id'], row['path'], row['symbol'], row['start_line'], row['end_line'], row['citation'], row['fingerprint'])
                             for row in current]
            if current_state != evidence_state:
                raise ModelError('evidence_unavailable')
        except ModelError:
            terminal(db, task, 'cancelled', 'evidence_unavailable')
            return
        if (db.scalar(select(InvestigationReport.id).where(InvestigationReport.investigation_id == parent_id).limit(1))
                or db.scalar(select(InvestigationRealReport.id).where(
                    InvestigationRealReport.investigation_id == parent_id).limit(1))):
            terminal(db, task, 'failed', 'report_exists')
            return
        report_class = InvestigationRealReport if real_selected else InvestigationReport
        context_metadata = None
        if model.provider == 'ollama':
            context_metadata = {
                'version': 'ollama-report-context-v1',
                'input_token_estimate': usage.input_token_estimate,
                'input_token_budget': usage.input_token_budget,
                'output_token_reserve': usage.output_token_reserve,
                'omitted_evidence_ids': list(usage.omitted_evidence_ids),
            }
            if controlled_selected:
                from app.modules.patches.inference_ledger import REASONING_VERSION
                if controlled_identity['version'] != REASONING_VERSION or controlled_identity['response_kind'] == 'controlled':
                    context_metadata['execution_mode'] = 'controlled'
        report_values = dict(id=str(uuid4()), report_job_id=job_id, investigation_id=parent_id,
            snapshot_id=snapshot_id, repository_id=repo_id, tenant_id=identity.tenant_id, commit_sha=commit,
            provider=model.provider, model=model.model, payload=draft, input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens, cost_microusd=usage.cost_microusd,
            input_truncated=package.truncated or usage.context_truncated)
        if report_class is InvestigationReport:
            report_values['context_metadata'] = context_metadata
        db.add(report_class(**report_values))
        terminal(db, task, 'completed', None)
    index_event('report_job_completed', job_id=job_id, repository_id=repo_id, snapshot_id=snapshot_id)

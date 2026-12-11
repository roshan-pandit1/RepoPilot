"""Controlled report jobs never accept a caller-supplied local provider."""
from sqlalchemy import select

from app.domain.models import InvestigationReport, InvestigationReportJob
from app.modules.investigation.report_worker import process_report
from test_auth_enrollment import github_auth as github_auth
from test_controlled_local_report import _submit_controlled, controlled_setup as controlled_setup


def test_controlled_worker_refuses_injected_provider_before_execution(client, factory, github_auth, controlled_setup):
    parent, _, _ = controlled_setup
    job = _submit_controlled(client, parent)
    called = []

    class SuppliedProvider:
        provider = 'ollama'
        model = 'synthetic'

        def generate(self, *_args, **_kwargs):
            called.append(True)
            raise AssertionError('injected provider must not run')

    process_report(job, factory, github_auth, model=SuppliedProvider())
    assert not called
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        assert task.status == 'failed'
        assert task.error_code == 'model_not_enabled'
        assert db.scalar(select(InvestigationReport)) is None

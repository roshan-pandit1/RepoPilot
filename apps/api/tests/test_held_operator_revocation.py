"""An operator can invalidate an unclaimed held-report authorization."""
from app.domain.models import InvestigationReport, InvestigationReportJob
from app.modules.investigation import controlled_report
from app.modules.investigation.report_worker import process_report
from app.modules.patches.inference_ledger import PilotLedger
from test_auth_enrollment import github_auth as github_auth
from test_controlled_local_report import controlled_setup as controlled_setup
from test_held_operator_report import approve, prepare, release


def test_invalidated_approval_after_queue_never_invokes_provider_or_publishes(
        client, factory, github_auth, controlled_setup, monkeypatch):
    parent, _, ledger_dir = controlled_setup
    prepared = prepare(client, parent)
    approve(ledger_dir, prepared)
    assert release(client, parent, prepared).status_code == 202
    PilotLedger(ledger_dir).invalidate(prepared['approval_key'])
    original = controlled_report._controlled_response
    chat_requests = []

    def observe(request):
        if request.url.path == '/api/chat':
            chat_requests.append(request.url.path)
        return original(request)

    monkeypatch.setattr(controlled_report, '_controlled_response', observe)
    process_report(prepared['report_job_id'], factory, github_auth)
    assert chat_requests == []
    with factory() as db:
        task = db.get(InvestigationReportJob, prepared['report_job_id'])
        assert task.status == 'failed' and task.error_code == 'model_not_enabled'
        assert db.query(InvestigationReport).count() == 0

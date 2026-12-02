"""Read-only presentation of a controlled report awaiting local approval."""
from datetime import timedelta

import pytest

from app.domain.models import (InvestigationControlledReportApproval, InvestigationReportJob,
                               InvestigationReportOutbox, now)
from test_auth_enrollment import github_auth as github_auth  # noqa: F401
from test_controlled_local_report import controlled_setup as controlled_setup  # noqa: F401
from test_held_operator_report import prepare
from test_investigation_reports import report_url


@pytest.mark.parametrize(('change', 'expected'), [
    ('none', 'pending'), ('expired', 'expired'), ('missing', 'unavailable'),
])
def test_held_approval_status_is_read_only(client, factory, controlled_setup, change, expected):
    parent, _, _ = controlled_setup
    job = prepare(client, parent)['report_job_id']
    with factory.begin() as db:
        approval = db.get(InvestigationControlledReportApproval, job)
        if change == 'expired':
            approval.expires_at = now() - timedelta(seconds=1)
        elif change == 'missing':
            db.delete(approval)
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        approval = db.get(InvestigationControlledReportApproval, job)
        before = (task.status, task.attempts, task.updated_at,
                  db.query(InvestigationReportOutbox).count(),
                  (approval.identity, approval.expires_at) if approval else None)
    response = client.get(report_url(parent))
    assert response.status_code == 200
    assert response.json()['approval_state'] == expected
    with factory() as db:
        task = db.get(InvestigationReportJob, job)
        approval = db.get(InvestigationControlledReportApproval, job)
        after = (task.status, task.attempts, task.updated_at,
                 db.query(InvestigationReportOutbox).count(),
                 (approval.identity, approval.expires_at) if approval else None)
        assert (approval is None) == (change == 'missing')
    assert before == after

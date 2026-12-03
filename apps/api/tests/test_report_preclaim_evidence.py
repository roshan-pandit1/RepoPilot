"""Changed evidence must stop a controlled report before its provider claim."""
import pytest

from app.domain.models import (CodeChunk, CodeSnapshot, InvestigationEvidenceManifest, InvestigationReport,
                               InvestigationReportJob, SnapshotPublication, now)
from app.modules.investigation import controlled_report
from app.modules.investigation.report_worker import process_report
from test_auth_enrollment import github_auth as github_auth
from test_controlled_local_report import controlled_setup as controlled_setup
from test_held_operator_report import approve, prepare, release


@pytest.mark.parametrize('tamper', ['source', 'manifest'])
def test_evidence_changed_during_provider_preflight_never_reaches_chat(
        client, factory, github_auth, controlled_setup, monkeypatch, tamper):
    parent, _, ledger_dir = controlled_setup
    prepared = prepare(client, parent)
    approve(ledger_dir, prepared)
    assert release(client, parent, prepared).status_code == 202
    original = controlled_report._controlled_response
    chat = []

    def tamper_before_claim(request):
        response = original(request)
        if request.url.path == '/api/show':
            with factory.begin() as db:
                if tamper == 'source':
                    chunk = db.query(CodeChunk).one()
                    chunk.source_text += '\n# changed after initial verification\n'
                else:
                    db.get(InvestigationEvidenceManifest, parent).digest = '0' * 64
        if request.url.path == '/api/chat':
            chat.append(True)
        return response

    monkeypatch.setattr(controlled_report, '_controlled_response', tamper_before_claim)
    process_report(prepared['report_job_id'], factory, github_auth)
    assert not chat
    with factory() as db:
        assert db.get(InvestigationReportJob, prepared['report_job_id']).status != 'completed'
        assert db.query(InvestigationReport).count() == 0


@pytest.mark.parametrize('revoke_at', ['/api/show', '/api/chat'])
def test_revoked_publication_cannot_be_sent_or_published(
        client, factory, github_auth, controlled_setup, monkeypatch, revoke_at):
    parent, snapshot_id, ledger_dir = controlled_setup
    with factory.begin() as db:
        snapshot = db.get(CodeSnapshot, snapshot_id)
        db.add(SnapshotPublication(snapshot_id=snapshot.id, repository_id=snapshot.repository_id,
            tenant_id=snapshot.tenant_id, commit_sha=snapshot.commit_sha, file_count=snapshot.file_count,
            chunk_count=snapshot.chunk_count, skipped_count=snapshot.skipped_count))
    prepared = prepare(client, parent)
    approve(ledger_dir, prepared)
    assert release(client, parent, prepared).status_code == 202
    original = controlled_report._controlled_response
    chat = []

    def revoke(request):
        response = original(request)
        if request.url.path == revoke_at:
            with factory.begin() as db:
                publication = db.get(SnapshotPublication, snapshot_id)
                publication.revoked_at, publication.revocation_reason = now(), 'security'
        if request.url.path == '/api/chat':
            chat.append(True)
        return response

    monkeypatch.setattr(controlled_report, '_controlled_response', revoke)
    process_report(prepared['report_job_id'], factory, github_auth)
    if revoke_at == '/api/show':
        assert not chat
    with factory() as db:
        assert db.get(InvestigationReportJob, prepared['report_job_id']).status != 'completed'
        assert db.query(InvestigationReport).count() == 0

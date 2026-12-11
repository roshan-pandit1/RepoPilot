"""Preserve existing report and idempotency rows while upgrading 0025 to 0026."""
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import JSON, bindparam, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from app.modules.investigation.retrieval import evidence_manifest_digest


def _exercise_migration(url, env):
    api = Path(__file__).resolve().parents[1]

    def alembic(*args):
        return subprocess.run([sys.executable, '-m', 'alembic', *args], cwd=api, env=env,
                              capture_output=True, text=True, check=True)

    alembic('upgrade', '0025')
    engine = create_engine(url, hide_parameters=True)
    commit = 'a' * 40
    request_key = '11111111-1111-4111-8111-111111111111'
    digest = evidence_manifest_digest(SimpleNamespace(id='inv', snapshot_id='snap', repository_id=20,
        tenant_id=1, snapshot_commit_sha=commit), [])
    payload = {'summary': 'Synthetic legacy report', 'hypotheses': [],
               'missing_evidence': ['Further evidence needed.'], 'next_steps': [], 'warnings': []}
    report = text("INSERT INTO investigation_reports(id,report_job_id,investigation_id,snapshot_id,repository_id,"
        "tenant_id,commit_sha,provider,model,payload,cost_microusd,input_truncated,created_at) "
        "VALUES ('report','report-job','inv','snap',20,1,:commit,'mock','deterministic-v1',:payload,0,:false,'2026-01-01')")
    report = report.bindparams(bindparam('payload', type_=JSON))
    with engine.begin() as db:
        if db.dialect.name == 'sqlite':
            db.execute(text('PRAGMA foreign_keys=ON'))
        for sql, values in [
            ("INSERT INTO tenants(id,name) VALUES (1,'fixture')", {}),
            ("INSERT INTO users(id,github_user_id,login) VALUES (1,1,'fixture')", {}),
            ("INSERT INTO memberships(tenant_id,user_id) VALUES (1,1)", {}),
            ("INSERT INTO installations(id,tenant_id,active) VALUES (10,1,:true)", {'true': True}),
            ("INSERT INTO repositories(id,tenant_id,installation_id,full_name,enabled) VALUES (20,1,10,'fixture/public',:true)", {'true': True}),
            ("INSERT INTO auth_sessions(id_hash,user_id,tenant_id,github_token_ciphertext,csrf_hash,expires_at) VALUES ('session',1,1,'fixture','fixture','2030-01-01')", {}),
            ("INSERT INTO code_snapshots(id,repository_id,tenant_id,commit_sha,published,created_at,file_count,chunk_count,skipped_count) VALUES ('snap',20,1,:commit,:true,'2026-01-01',0,0,0)", {'commit': commit, 'true': True}),
            ("INSERT INTO investigation_jobs(id,repository_id,tenant_id,user_id,session_hash,issue_id,issue_number,issue_updated_at,context_retrieved_at,status,attempts,created_at,updated_at,completed_at,operation,snapshot_id,snapshot_commit_sha,source_repository_name,query_version,query_limit,per_query_limit,evidence_limit,query_body_limit) VALUES ('inv',20,1,1,'session',31,3,'2026-01-01','2026-01-01','completed',1,'2026-01-01','2026-01-01','2026-01-01','code_evidence','snap',:commit,'fixture/public','terms-v1',3,10,20,4000)", {'commit': commit}),
            ("INSERT INTO investigation_evidence_manifests(job_id,snapshot_id,repository_id,tenant_id,commit_sha,evidence_count,digest,version,recorded_at) VALUES ('inv','snap',20,1,:commit,0,:digest,'evidence-v1','2026-01-01')", {'commit': commit, 'digest': digest}),
            ("INSERT INTO investigation_requests(tenant_id,user_id,request_key,repository_id,job_id,payload_sha256,created_at) VALUES (1,1,:key,20,'inv',:hash,'2026-01-01')", {'key': request_key, 'hash': 'b' * 64}),
            ("INSERT INTO investigation_report_jobs(id,investigation_id,snapshot_id,repository_id,tenant_id,user_id,session_hash,status,attempts,created_at,updated_at) VALUES ('report-job','inv','snap',20,1,1,'session','completed',1,'2026-01-01','2026-01-01')", {}),
            ("INSERT INTO investigation_report_outbox(job_id,repository_id,tenant_id,status,attempts,next_dispatch_at) VALUES ('report-job',20,1,'processed',1,'2026-01-01')", {}),
        ]:
            db.execute(text(sql), values)
        db.execute(report, {'commit': commit, 'payload': payload, 'false': False})
    engine.dispose()

    alembic('upgrade', '0026')
    engine = create_engine(url, hide_parameters=True)
    with engine.connect() as db:
        assert db.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '0026'
        assert tuple(db.execute(text("SELECT status,attempts,controlled_selection FROM investigation_report_jobs WHERE id='report-job'")).one()) == ('completed', 1, False)
        result = db.execute(text("SELECT provider,model,payload,context_metadata FROM investigation_reports WHERE id='report'").columns(payload=JSON)).one()
        assert tuple(result) == ('mock', 'deterministic-v1', payload, None)
        assert tuple(db.execute(text("SELECT request_key,repository_id,job_id,payload_sha256 FROM investigation_requests WHERE tenant_id=1 AND user_id=1")).one()) == (request_key, 20, 'inv', 'b' * 64)
        assert tuple(db.execute(text("SELECT version,digest,evidence_count FROM investigation_evidence_manifests WHERE job_id='inv'")).one()) == ('evidence-v1', digest, 0)
        assert tuple(db.execute(text("SELECT status,attempts FROM investigation_report_outbox WHERE job_id='report-job'")).one()) == ('processed', 1)
        assert db.execute(text('SELECT count(*) FROM investigation_controlled_report_approvals')).scalar_one() == 0
    engine.dispose()
    # Drift is meaningful against current metadata only after reaching head.
    alembic('upgrade', 'head')
    assert 'No new upgrade operations detected' in alembic('check').stdout


def test_sqlite_0025_legacy_report_and_request_survive_0026(tmp_path):
    url = f'sqlite:///{tmp_path / "report-migration.db"}'
    env = {**os.environ, 'APP_ENV': 'test', 'DATABASE_URL': url,
           'GITHUB_WEBHOOK_SECRET': 'fixture-' + 'x' * 40, 'DEMO_AUTH_ENABLED': 'false',
           'GITHUB_OAUTH_ENABLED': 'false', 'EMBEDDING_PROVIDER': 'disabled'}
    _exercise_migration(url, env)


def test_postgres_0025_legacy_report_and_request_survive_0026():
    raw_url = os.environ.get('TEST_DATABASE_URL')
    if not raw_url:
        pytest.skip('Verified disposable PostgreSQL target required')
    url = make_url(raw_url)
    if (url.get_backend_name() != 'postgresql' or not (url.database or '').startswith('repopilot_5b2b_')
            or url.host != '127.0.0.1' or url.username != 'repopilot_fixture' or not url.port):
        pytest.skip('Dedicated 5b2b PostgreSQL target required')
    schema = 'legacy0026_' + uuid4().hex
    admin = create_engine(url, hide_parameters=True)
    with admin.begin() as db:
        identity = db.execute(text("select current_database(),current_user,shobj_description(oid,'pg_database') "
                                   "from pg_database where datname=current_database()")).one()
        assert tuple(identity) == (url.database, url.username, 'repopilot-phase2d-suite-v1')
        db.execute(CreateSchema(schema))
    scoped = url.update_query_dict({'options': f'-csearch_path={schema},public'})
    env = {**os.environ, 'APP_ENV': 'test', 'DATABASE_URL': scoped.render_as_string(hide_password=False),
           'ALEMBIC_VERSION_TABLE_SCHEMA': schema, 'GITHUB_WEBHOOK_SECRET': 'fixture-' + 'x' * 40,
           'DEMO_AUTH_ENABLED': 'false', 'GITHUB_OAUTH_ENABLED': 'false', 'EMBEDDING_PROVIDER': 'disabled'}
    try:
        _exercise_migration(scoped, env)
    finally:
        with admin.begin() as db:
            db.execute(DropSchema(schema, cascade=True))
        admin.dispose()

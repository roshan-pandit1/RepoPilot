"""Qualify held report schema on a fresh database and a legacy 0026 database."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateSchema, DropSchema


def _exercise(url, env, *, fresh):
    api = Path(__file__).resolve().parents[1]

    def alembic(*args):
        return subprocess.run([sys.executable, '-m', 'alembic', *args], cwd=api, env=env,
                              capture_output=True, text=True, check=True)

    if not fresh:
        if env.get('ALEMBIC_VERSION_TABLE_SCHEMA'):
            from app.evaluation.execution_schema import require_execution_schema
            from app.modules.investigation.report_model import ModelError
            alembic('upgrade', '0013')
            probe = create_engine(url, hide_parameters=True)
            with probe.connect() as db, pytest.raises(ModelError, match='approval_invalid'):
                require_execution_schema(db, probe.url.database)
            probe.dispose()
        alembic('upgrade', '0026')
        engine = create_engine(url, hide_parameters=True)
        with engine.begin() as db:
            for statement in (
                "INSERT INTO tenants(id,name) VALUES (1,'fixture')",
                "INSERT INTO users(id,github_user_id,login) VALUES (1,1,'fixture')",
                "INSERT INTO memberships(tenant_id,user_id) VALUES (1,1)",
                "INSERT INTO installations(id,tenant_id,active) VALUES (10,1,true)",
                "INSERT INTO repositories(id,tenant_id,installation_id,full_name,enabled) VALUES (20,1,10,'fixture/public',true)",
                "INSERT INTO auth_sessions(id_hash,user_id,tenant_id,github_token_ciphertext,csrf_hash,expires_at) VALUES ('session',1,1,'fixture','fixture','2030-01-01')",
                "INSERT INTO code_snapshots(id,repository_id,tenant_id,commit_sha,published,created_at,file_count,chunk_count,skipped_count) VALUES ('snap',20,1,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',true,'2026-01-01',0,0,0)",
                "INSERT INTO investigation_jobs(id,repository_id,tenant_id,user_id,session_hash,issue_id,issue_number,issue_updated_at,context_retrieved_at,status,attempts,created_at,updated_at,completed_at,operation,snapshot_id,snapshot_commit_sha,source_repository_name,query_version,query_limit,per_query_limit,evidence_limit,query_body_limit) VALUES ('inv',20,1,1,'session',31,3,'2026-01-01','2026-01-01','completed',1,'2026-01-01','2026-01-01','2026-01-01','code_evidence','snap','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','fixture/public','terms-v1',3,10,20,4000)",
                "INSERT INTO investigation_report_jobs(id,investigation_id,snapshot_id,repository_id,tenant_id,user_id,session_hash,status,attempts,created_at,updated_at) VALUES ('report-job','inv','snap',20,1,1,'session','queued',0,'2026-01-01','2026-01-01')",
                "INSERT INTO investigation_report_outbox(job_id,repository_id,tenant_id,status,attempts,next_dispatch_at) VALUES ('report-job',20,1,'pending',0,'2026-01-01')",
            ):
                db.execute(text(statement))
        engine.dispose()
        alembic('upgrade', '0027')
        engine = create_engine(url, hide_parameters=True)
        with engine.begin() as db:
            db.execute(text("INSERT INTO investigation_reports (id,report_job_id,investigation_id,snapshot_id,"
                            "repository_id,tenant_id,commit_sha,provider,model,payload,input_truncated,created_at) "
                            "VALUES ('report','report-job','inv','snap',20,1,:sha,'ollama','qwen2.5-coder:7b',"
                            "'{}',false,'2026-01-01')"), {"sha": "a" * 40})
        engine.dispose()
        alembic('upgrade', '0028')
        if env.get('ALEMBIC_VERSION_TABLE_SCHEMA'):
            probe = create_engine(url, hide_parameters=True)
            with probe.connect() as db, pytest.raises(ModelError, match='approval_invalid'):
                require_execution_schema(db, probe.url.database)
            probe.dispose()
    alembic('upgrade', 'head')
    engine = create_engine(url, hide_parameters=True)
    with engine.begin() as db:
        assert db.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '0029'
        if engine.dialect.name == 'postgresql':
            from app.evaluation.execution_schema import require_execution_schema
            require_execution_schema(db, engine.url.database)
        if not fresh:
            select_model = text("SELECT model FROM investigation_reports WHERE id='report'")
            assert db.execute(select_model).scalar_one() == 'qwen2.5-coder:7b'
            update = text("UPDATE investigation_reports SET model=:model WHERE id='report'")
            db.execute(update, {"model": "qwen2.5-coder:1.5b"})
            assert db.execute(select_model).scalar_one() == 'qwen2.5-coder:1.5b'
            with pytest.raises(IntegrityError), db.begin_nested():
                db.execute(update, {"model": "unknown"})
            row = db.execute(text("SELECT status,attempts,controlled_selection FROM investigation_report_jobs WHERE id='report-job'")).one()
            assert tuple(row) == ('queued', 0, False)
            outbox = db.execute(text("SELECT status,attempts FROM investigation_report_outbox WHERE job_id='report-job'")).one()
            assert tuple(outbox) == ('pending', 0)
            db.execute(text("UPDATE investigation_report_jobs SET status='held' WHERE id='report-job'"))
            assert db.execute(text("SELECT status FROM investigation_report_jobs WHERE id='report-job'")).scalar_one() == 'held'
    engine.dispose()
    assert 'No new upgrade operations detected' in alembic('check').stdout


@pytest.mark.parametrize('fresh', [True, False], ids=['fresh', 'upgrade-0026'])
def test_sqlite_held_report_migration(tmp_path, fresh):
    url = f'sqlite:///{tmp_path / "held-report.db"}'
    env = {**os.environ, 'APP_ENV': 'test', 'DATABASE_URL': url,
           'GITHUB_WEBHOOK_SECRET': 'fixture-' + 'x' * 40, 'DEMO_AUTH_ENABLED': 'false',
           'GITHUB_OAUTH_ENABLED': 'false', 'EMBEDDING_PROVIDER': 'disabled'}
    env.pop('ALEMBIC_VERSION_TABLE_SCHEMA', None)
    _exercise(url, env, fresh=fresh)


@pytest.mark.parametrize('fresh', [True, False], ids=['fresh', 'upgrade-0026'])
def test_postgres_held_report_migration(fresh):
    raw_url = os.environ.get('TEST_DATABASE_URL')
    if not raw_url:
        pytest.skip('Verified disposable PostgreSQL target required')
    url = make_url(raw_url)
    if (url.get_backend_name() != 'postgresql' or not (url.database or '').startswith('repopilot_5b2b_')
            or url.host != '127.0.0.1' or url.username != 'repopilot_fixture' or not url.port):
        pytest.skip('Dedicated 5b2b PostgreSQL target required')
    schema = 'held0027_' + uuid4().hex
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
        _exercise(scoped, env, fresh=fresh)
    finally:
        with admin.begin() as db:
            db.execute(DropSchema(schema, cascade=True))
        admin.dispose()

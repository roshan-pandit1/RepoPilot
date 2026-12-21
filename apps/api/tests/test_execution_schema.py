import pytest
from sqlalchemy import text

from app.evaluation.execution_schema import QUALIFIED_EXECUTION_HEAD, require_execution_schema
from app.modules.investigation.report_model import ModelError


def test_managed_executor_schema_accepts_current_0029_postgres(factory):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL schema qualification required')
    with factory.begin() as db:
        db.execute(text('CREATE TABLE alembic_version (version_num varchar(32) NOT NULL)'))
        db.execute(text('INSERT INTO alembic_version (version_num) VALUES (:revision)'),
                   {'revision': QUALIFIED_EXECUTION_HEAD})
        try:
            require_execution_schema(db.connection(), db.bind.url.database)
            with pytest.raises(ModelError, match='approval_invalid'):
                require_execution_schema(db.connection(), 'not_the_executor_database')
            with db.begin_nested() as savepoint:
                db.execute(text('ALTER TABLE investigation_executor_approvals DROP CONSTRAINT ck_executor_approval_state'))
                with pytest.raises(ModelError, match='approval_invalid'):
                    require_execution_schema(db.connection(), db.bind.url.database)
                savepoint.rollback()
            with db.begin_nested() as savepoint:
                db.execute(text('ALTER TABLE investigation_provider_token_counts '
                                'DROP CONSTRAINT fk_provider_count_job_owner, '
                                'ADD CONSTRAINT fk_provider_count_job_owner FOREIGN KEY (job_id) '
                                'REFERENCES investigation_report_jobs(id)'))
                with pytest.raises(ModelError, match='approval_invalid'):
                    require_execution_schema(db.connection(), db.bind.url.database)
                savepoint.rollback()
        finally:
            db.execute(text('DROP TABLE alembic_version'))


def test_managed_executor_schema_rejects_wrong_database_revision(factory):
    if factory.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL schema qualification required')
    with factory.begin() as db:
        db.execute(text('CREATE TABLE alembic_version (version_num varchar(32) NOT NULL)'))
        db.execute(text("INSERT INTO alembic_version (version_num) VALUES ('0013')"))
        try:
            with pytest.raises(ModelError, match='approval_invalid'):
                require_execution_schema(db.connection(), db.bind.url.database)
        finally:
            db.execute(text('DROP TABLE alembic_version'))

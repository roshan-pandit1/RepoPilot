"""Bind versioned retrieval provenance without changing historical evidence-v1."""
from alembic import op
import sqlalchemy as sa

revision = '0024'
down_revision = '0023'
branch_labels = None
depends_on = None


def upgrade():
    # Add a column-level check without rebuilding the job table on SQLite.
    # Rebuilding would lose older unnamed checks during SQLite reflection.
    op.add_column('investigation_jobs', sa.Column('evidence_manifest_version', sa.String(20),
        sa.CheckConstraint("evidence_manifest_version IN ('evidence-v1', 'evidence-v2')",
                           name='ck_investigation_manifest_version'),
        nullable=False, server_default='evidence-v1'))
    dialect = op.get_bind().dialect.name
    if dialect == 'postgresql':
        op.execute('''CREATE FUNCTION repopilot_immutable_evidence_version() RETURNS trigger AS $$
        BEGIN
          IF NEW.evidence_manifest_version IS DISTINCT FROM OLD.evidence_manifest_version THEN
            RAISE EXCEPTION 'evidence manifest version is immutable' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END;
        $$ LANGUAGE plpgsql''')
        op.execute('''CREATE TRIGGER trg_immutable_evidence_version
        BEFORE UPDATE OF evidence_manifest_version ON investigation_jobs
        FOR EACH ROW EXECUTE FUNCTION repopilot_immutable_evidence_version()''')
    elif dialect == 'sqlite':
        op.execute('''CREATE TRIGGER trg_immutable_evidence_version
        BEFORE UPDATE OF evidence_manifest_version ON investigation_jobs FOR EACH ROW
        WHEN OLD.evidence_manifest_version IS NOT NEW.evidence_manifest_version
        BEGIN SELECT RAISE(ABORT, 'evidence manifest version is immutable'); END''')
    else:
        raise RuntimeError('unsupported database for immutable evidence version')
    with op.batch_alter_table('investigation_evidence') as batch:
        batch.add_column(sa.Column('retrieval_provenance', sa.JSON(), nullable=True))
        batch.drop_constraint('ck_evidence_rank_method', type_='check')
        batch.create_check_constraint('ck_evidence_rank_method',
            "rank > 0 AND query_rank > 0 AND method IN ('keyword', 'symbol', 'semantic', 'fused') "
            "AND (method = 'keyword' OR retrieval_provenance IS NOT NULL)")
    with op.batch_alter_table('investigation_evidence_manifests') as batch:
        batch.drop_constraint('ck_evidence_manifest_version', type_='check')
        batch.create_check_constraint('ck_evidence_manifest_version',
            "version IN ('evidence-v1', 'evidence-v2')")


def downgrade():
    raise RuntimeError('retrieval provenance downgrade is not supported')

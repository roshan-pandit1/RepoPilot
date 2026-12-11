"""Allow report jobs to await a separately recorded operator approval."""
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("investigation_report_jobs") as batch:
        batch.drop_constraint("ck_report_job_status", type_="check")
        batch.create_check_constraint("ck_report_job_status",
            "status IN ('held', 'queued', 'running', 'completed', 'failed', 'cancelled') AND attempts >= 0")


def downgrade():
    raise RuntimeError("held report job downgrade is not supported")

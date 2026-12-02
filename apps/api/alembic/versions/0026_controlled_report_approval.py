"""Bind controlled synthetic report consent to its authenticated job."""
from alembic import op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("investigation_report_jobs", sa.Column("controlled_selection", sa.Boolean(),
        nullable=False, server_default=sa.false()))
    op.create_table("investigation_controlled_report_approvals",
        sa.Column("job_id", sa.String(36), primary_key=True),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("session_hash", sa.String(), sa.ForeignKey("auth_sessions.id_hash"), nullable=False),
        sa.Column("identity", sa.JSON(), nullable=False),
        sa.Column("request_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id", "repository_id", "tenant_id"],
            ["investigation_report_jobs.id", "investigation_report_jobs.repository_id",
             "investigation_report_jobs.tenant_id"], name="fk_controlled_report_job_owner"),
        sa.CheckConstraint("length(request_sha256) = 64", name="ck_controlled_report_request_sha256"))


def downgrade():
    raise RuntimeError("controlled report approval downgrade is not supported")

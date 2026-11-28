"""Persist logical investigation request identities without backfilling legacy jobs."""
from alembic import op
import sqlalchemy as sa

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "investigation_requests",
        sa.Column("tenant_id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("request_key", sa.String(36), primary_key=True),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id", "repository_id", "tenant_id"],
                                ["investigation_jobs.id", "investigation_jobs.repository_id", "investigation_jobs.tenant_id"],
                                name="fk_investigation_request_job_owner"),
        sa.CheckConstraint("length(request_key) = 36 AND length(payload_sha256) = 64",
                           name="ck_investigation_request_identity"),
    )


def downgrade():
    op.drop_table("investigation_requests")

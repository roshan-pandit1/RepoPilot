"""Allow only the pinned, guarded local report identity alongside mock reports."""
from alembic import op
import sqlalchemy as sa

revision = '0025'
down_revision = '0024'
branch_labels = None
depends_on = None


def upgrade():
    # Keep this provider identity narrow. OpenAI reports continue to use their
    # separately approved InvestigationRealReport path.
    with op.batch_alter_table('investigation_reports') as batch:
        batch.drop_constraint('ck_report_mock_provider', type_='check')
        batch.create_check_constraint(
            'ck_report_mock_provider',
            "(provider = 'mock' AND model = 'deterministic-v1') OR "
            "(provider = 'ollama' AND model = 'qwen2.5-coder:7b')",
        )
        batch.add_column(sa.Column('context_metadata', sa.JSON(), nullable=True))


def downgrade():
    raise RuntimeError('guarded local report identity downgrade is not supported')

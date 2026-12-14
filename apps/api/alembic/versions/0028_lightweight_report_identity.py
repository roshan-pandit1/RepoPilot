"""Permit persistence of the second pinned local report model."""

from alembic import op

revision = '0028'
down_revision = '0027'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('investigation_reports') as batch:
        batch.drop_constraint('ck_report_mock_provider', type_='check')
        batch.create_check_constraint(
            'ck_report_mock_provider',
            "(provider = 'mock' AND model = 'deterministic-v1') OR "
            "(provider = 'ollama' AND model IN ('qwen2.5-coder:7b', 'qwen2.5-coder:1.5b'))",
        )


def downgrade():
    raise RuntimeError('Downgrade would invalidate persisted lightweight reports')

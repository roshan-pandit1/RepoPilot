"""Add a separate zero-cost Groq identity to the existing managed report ledger."""
from alembic import op

revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None

# Immutable SQL, independent of application metadata.
_CHECKS = (
    ('investigation_experiments', 'ck_experiment_limits',
        "mode IN ('actual', 'simulated') AND ((provider = 'openai' AND budget_microusd > 0 AND "
        "investigation_budget_microusd > 0) OR (provider = 'groq' AND model = 'openai/gpt-oss-120b' AND "
        "budget_microusd = 0 AND investigation_budget_microusd = 0 AND max_concurrent = 1 AND max_requests = 1 "
        "AND max_input_tokens = 4096 AND max_output_tokens = 1024)) AND max_input_tokens > 0 AND "
        "max_output_tokens > 0 AND max_concurrent > 0 AND max_requests > 0"),
    ('investigation_usage_reservations', 'ck_usage_reservation',
        "state IN ('reserved', 'sent', 'known', 'uncertain') AND mode IN ('actual', 'simulated') AND "
        "max_input_tokens > 0 AND max_output_tokens > 0 AND ((model <> 'openai/gpt-oss-120b' AND "
        "reserved_microusd > 0 AND input_rate_tenths > 0 AND output_rate_tenths > 0) OR (model = "
        "'openai/gpt-oss-120b' AND pricing_policy = 'groq-free-only-v1' AND reserved_microusd = 0 AND "
        "max_input_tokens = 4096 AND max_output_tokens = 1024 AND input_rate_tenths = 0 AND output_rate_tenths = "
        "0)) AND (accounted_microusd IS NULL OR accounted_microusd >= 0) AND (input_tokens IS NULL OR "
        "input_tokens >= 0) AND (output_tokens IS NULL OR output_tokens >= 0) AND ((state = 'known' AND "
        "accounted_microusd IS NOT NULL AND accounted_microusd <= reserved_microusd AND input_tokens IS NOT NULL "
        "AND output_tokens IS NOT NULL) OR (state <> 'known' AND accounted_microusd IS NULL AND input_tokens IS "
        "NULL AND output_tokens IS NULL))"),
    ('investigation_executor_approvals', 'ck_executor_approval_state',
        "state IN ('ready', 'consumed') AND mode IN ('simulated', 'actual') AND (provider = 'openai' OR "
        "(provider = 'groq' AND model = 'openai/gpt-oss-120b')) AND ((state = 'ready' AND consumed_at IS NULL) "
        "OR (state = 'consumed' AND consumed_at IS NOT NULL))"),
    ('investigation_real_reports', 'ck_real_report_provider',
        "(provider = 'openai' AND model = 'gpt-5.6-terra') OR (provider = 'groq' AND model = "
        "'openai/gpt-oss-120b' AND cost_microusd IS NOT NULL AND cost_microusd = 0 AND input_tokens IS NOT NULL "
        "AND input_tokens BETWEEN 1 AND 4096 AND output_tokens IS NOT NULL AND output_tokens BETWEEN 1 AND 1024)"),
)


def upgrade():
    for table, name, clause in _CHECKS:
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(name, type_='check')
            batch.create_check_constraint(name, clause)


def downgrade():
    raise RuntimeError('Downgrade would invalidate Groq approvals, usage and report history')

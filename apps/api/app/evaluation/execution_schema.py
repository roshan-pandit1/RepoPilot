"""Fail-closed schema qualification for the approved managed-provider executor."""
from sqlalchemy import inspect, text

from app.modules.investigation.report_model import ModelError

QUALIFIED_EXECUTION_HEAD = '0029'
_REQUIRED_TABLES = {
    'investigation_experiments': {'ck_experiment_limits'},
    'investigation_real_reports': {'ck_real_report_provider', 'fk_real_report_job_full_owner'},
    'investigation_provider_selections': {'fk_provider_selection_job', 'fk_provider_selection_experiment'},
    'investigation_executor_approvals': {'fk_executor_approval_selection', 'ck_executor_approval_state'},
    'investigation_provider_token_counts': {'fk_provider_count_selection', 'fk_provider_count_job_owner',
                                            'ck_provider_count_state'},
    'investigation_usage_reservations': {'fk_usage_selection', 'fk_usage_experiment', 'fk_usage_job', 'ck_usage_reservation'},
}
# Check both ends of ownership constraints. A same-name FK on job_id alone
# would not enforce the tenant, source snapshot and experiment bindings.
_SELECTION = (('job_id', 'experiment_id', 'tenant_id'), 'investigation_provider_selections',
              ('job_id', 'experiment_id', 'tenant_id'))
_EXPERIMENT = (('experiment_id', 'tenant_id'), 'investigation_experiments', ('id', 'tenant_id'))
_JOB = (('job_id', 'investigation_id', 'snapshot_id', 'repository_id', 'tenant_id'),
        'investigation_report_jobs', ('id', 'investigation_id', 'snapshot_id', 'repository_id', 'tenant_id'))
_FOREIGN_KEYS = {
    'fk_real_report_job_full_owner': (('report_job_id', *_JOB[0][1:]), _JOB[1], _JOB[2]),
    'fk_provider_selection_job': (('job_id', 'repository_id', 'tenant_id'),
                                  'investigation_report_jobs', ('id', 'repository_id', 'tenant_id')),
    'fk_provider_selection_experiment': _EXPERIMENT,
    'fk_executor_approval_selection': _SELECTION,
    'fk_provider_count_selection': _SELECTION,
    'fk_provider_count_job_owner': _JOB,
    'fk_usage_job': _JOB,
    'fk_usage_selection': _SELECTION,
    'fk_usage_experiment': _EXPERIMENT,
}
_REQUIRED_UNIQUES = {
    'investigation_usage_reservations': {('job_id',)},
    'investigation_provider_selections': {('job_id',), ('job_id', 'experiment_id', 'tenant_id')},
    'investigation_executor_approvals': {('job_id',), ('experiment_id',)},
    'investigation_provider_token_counts': {('job_id',), ('experiment_id',)},
}
_REQUIRED_COLUMNS = {
    'investigation_experiments': {'provider', 'model', 'mode', 'budget_microusd', 'investigation_budget_microusd'},
    'investigation_real_reports': {'report_job_id', 'provider', 'model', 'cost_microusd', 'input_tokens', 'output_tokens'},
    'investigation_provider_selections': {'job_id', 'repository_id', 'tenant_id', 'experiment_id'},
    'investigation_executor_approvals': {'job_id', 'experiment_id', 'tenant_id', 'snapshot_id',
        'source_commit', 'fixture_id', 'mode', 'provider', 'model', 'request_sha256', 'manifest_sha256',
        'state', 'expires_at', 'consumed_at'},
    'investigation_provider_token_counts': {'job_id', 'experiment_id', 'tenant_id', 'snapshot_id',
        'source_commit', 'fixture_id', 'generation_sha256', 'count_sha256', 'manifest_sha256',
        'binding_sha256', 'max_input_tokens', 'max_output_tokens', 'status', 'fee_state',
        'fee_reserved_microusd', 'generation_approval_id'},
    'investigation_usage_reservations': {'job_id', 'experiment_id', 'tenant_id', 'snapshot_id',
        'state', 'mode', 'reserved_microusd', 'max_input_tokens', 'max_output_tokens',
        'pricing_policy', 'input_rate_tenths', 'output_rate_tenths'},
}


def require_execution_schema(connection, expected_database):
    """Require the reviewed migration head and the constraints used by approval/accounting.

    The old 0013 pin predates current application migrations. Advancing the pin alone
    could accept altered constraints, so check the present head and its safety objects.
    A later migration needs a new reviewed qualification and deliberate head update.
    """
    if connection.dialect.name != 'postgresql' or not expected_database:
        raise ModelError('approval_invalid')
    try:
        database = connection.execute(text('select current_database()')).scalar_one()
        revisions = connection.execute(text('select version_num from alembic_version')).scalars().all()
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
        if database != expected_database or revisions != [QUALIFIED_EXECUTION_HEAD]:
            raise ModelError('approval_invalid')
        for table, constraints in _REQUIRED_TABLES.items():
            if table not in tables:
                raise ModelError('approval_invalid')
            checks = {item['name'] for item in inspector.get_check_constraints(table)}
            keys = {item['name']: (tuple(item['constrained_columns']), item['referred_table'],
                                   tuple(item['referred_columns']))
                    for item in inspector.get_foreign_keys(table)
                    if item.get('referred_schema') in (None, inspector.default_schema_name)}
            for name in constraints:
                if name in _FOREIGN_KEYS:
                    if keys.get(name) != _FOREIGN_KEYS[name]:
                        raise ModelError('approval_invalid')
                elif name not in checks:
                    raise ModelError('approval_invalid')
            unvalidated = connection.execute(text(
                'SELECT conname FROM pg_catalog.pg_constraint WHERE conrelid = to_regclass(:table) '
                'AND NOT convalidated'), {'table': table}).scalars()
            if constraints.intersection(unvalidated):
                raise ModelError('approval_invalid')
            columns = {item['name'] for item in inspector.get_columns(table)}
            if not _REQUIRED_COLUMNS[table] <= columns:
                raise ModelError('approval_invalid')
        for table, expected in _REQUIRED_UNIQUES.items():
            actual = {tuple(item['column_names']) for item in inspector.get_unique_constraints(table)}
            primary_key = inspector.get_pk_constraint(table).get('constrained_columns') or []
            actual.add(tuple(primary_key))
            if not expected <= actual:
                raise ModelError('approval_invalid')
    except ModelError:
        raise
    except Exception:
        raise ModelError('approval_invalid') from None

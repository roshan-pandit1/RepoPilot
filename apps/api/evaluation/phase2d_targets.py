"""Opt-in pytest routing for separately marked, disposable PostgreSQL targets.

The capture and parser-drift tests intentionally have different database
identity guards from the provider tests. Validate every target before any
test fixture can create or drop tables; never enable this plugin by default.
"""

import os
import re

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def _verified_target(value, role, pattern, marker):
    try:
        url = make_url(value)
    except Exception as exc:
        raise pytest.UsageError("invalid disposable test target") from exc
    if not (url.drivername == "postgresql+psycopg" and url.host == "127.0.0.1"
            and url.port and url.port > 1024 and url.port != 5432
            and url.username == role and not url.password and not url.query
            and re.fullmatch(pattern, url.database or "")):
        raise pytest.UsageError("unrecognized disposable test target")
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as connection:
            identity = connection.execute(text(
                "SELECT current_database(), current_user, "
                "shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname=current_database()"
            )).one()
            count = connection.execute(text(
                "SELECT count(*) FROM pg_tables WHERE schemaname='public'"
            )).scalar_one()
            if tuple(identity) != (url.database, role, marker) or count:
                raise pytest.UsageError("disposable test marker or empty schema mismatch")
    finally:
        engine.dispose()
    return value


def pytest_configure(config):
    if os.environ.get("APP_ENV") != "test":
        raise pytest.UsageError("phase2d target router requires test mode")
    config._phase2d_main = _verified_target(
        os.environ.get("RP_PHASE2D_MAIN_URL", ""), "repopilot_fixture",
        r"repopilot_5b2b_[a-f0-9]{16}", "repopilot-phase2d-suite-v1")
    config._phase2d_capture = _verified_target(
        os.environ.get("RP_PHASE2D_CAPTURE_URL", ""), "capture_fixture",
        r"repopilot_capture_disposable_[a-f0-9]{16}", "repopilot-synthetic-capture-v1")
    config._phase2d_drift = _verified_target(
        os.environ.get("RP_PHASE2D_DRIFT_URL", ""), "capture_fixture",
        r"repopilot_5b1_checks_[a-f0-9]{16}", "repopilot-synthetic-capture-v1")


def pytest_runtest_setup(item):
    path = str(item.path).replace("\\", "/")
    if path.endswith("/tests/test_synthetic_capture.py"):
        target = item.config._phase2d_capture
    elif path.endswith("/tests/test_supervised_parser_postgres_drift.py"):
        target = item.config._phase2d_drift
    else:
        target = item.config._phase2d_main
    os.environ["TEST_DATABASE_URL"] = target

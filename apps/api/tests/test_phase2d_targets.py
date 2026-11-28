"""The opt-in suite router must reject unsafe targets before connecting."""

import pytest

from evaluation import phase2d_targets


@pytest.mark.parametrize("url", [
    "postgresql+psycopg://repopilot_fixture@database:15432/repopilot_5b2b_0123456789abcdef",
    "postgresql+psycopg://repopilot_fixture@127.0.0.1:5432/repopilot_5b2b_0123456789abcdef",
    "postgresql+psycopg://repopilot_fixture:secret@127.0.0.1:15432/repopilot_5b2b_0123456789abcdef",
    "postgresql+psycopg://repopilot_fixture@127.0.0.1:15432/repopilot",
    "postgresql+psycopg://other@127.0.0.1:15432/repopilot_5b2b_0123456789abcdef",
    "postgresql+psycopg://repopilot_fixture@127.0.0.1:15432/repopilot_5b2b_0123456789abcdef?sslmode=require",
])
def test_unsafe_target_is_rejected_before_connecting(url, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("unsafe target must not connect")

    monkeypatch.setattr(phase2d_targets, "create_engine", forbidden)
    with pytest.raises(pytest.UsageError):
        phase2d_targets._verified_target(url, "repopilot_fixture",
                                         r"repopilot_5b2b_[a-f0-9]{16}",
                                         "repopilot-phase2d-suite-v1")


def test_production_mode_is_rejected_before_connecting(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(pytest.UsageError, match="requires test mode"):
        phase2d_targets.pytest_configure(object())


@pytest.mark.parametrize(("marker", "table_count"), [
    ("wrong-marker", 0), ("repopilot-phase2d-suite-v1", 1),
])
def test_unmarked_or_nonempty_database_is_rejected(monkeypatch, marker, table_count):
    class Result:
        def one(self):
            return ("repopilot_5b2b_0123456789abcdef", "repopilot_fixture", marker)

        def scalar_one(self):
            return table_count

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, _statement):
            return Result()

    class Engine:
        def connect(self):
            return Connection()

        def dispose(self):
            pass

    monkeypatch.setattr(phase2d_targets, "create_engine", lambda *_a, **_k: Engine())
    with pytest.raises(pytest.UsageError, match="marker or empty schema mismatch"):
        phase2d_targets._verified_target(
            "postgresql+psycopg://repopilot_fixture@127.0.0.1:15432/"
            "repopilot_5b2b_0123456789abcdef", "repopilot_fixture",
            r"repopilot_5b2b_[a-f0-9]{16}", "repopilot-phase2d-suite-v1")

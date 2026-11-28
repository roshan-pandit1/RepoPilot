"""Unit tests for the test-only fixture; no network and no application database."""
import os
import shutil
from pathlib import Path

import pytest

from app.modules.github.client import GitHubFailure
from app.modules.ingestion.code_collect import collect_source
from app.modules.ingestion.code_snapshot import plan_snapshot
from evaluation.phase1f_fixture import BLOB, COMMIT, PATH, PROGRESS_REPO, REPO, FixtureGitHub, guard, verify_fixture

FIXTURE_DIR = os.environ.get('RP_PHASE1F_FIXTURE_DIR')
FIXTURE = Path(FIXTURE_DIR) if FIXTURE_DIR else Path(__file__).resolve().parents[1] / 'evaluation' / 'fixtures' / 'phase1f'


def valid_env():
    return {'APP_ENV': 'test', 'RP_PHASE1F_SYNTHETIC': '1', 'RP_PHASE1F_PROJECT': 'repopilot-p1b-pvrwr70k',
            'DATABASE_URL': 'postgresql+psycopg://fixture:fixture@postgres/repopilot_p1b',
            'REDIS_URL': 'redis://redis:6379/0', 'INVESTIGATION_PROVIDER': 'mock',
            'INVESTIGATION_REAL_ENABLED': 'false', 'PATCH_LOCAL_MODEL_ENABLED': 'false'}


def test_fixture_and_git_objects_verify():
    assert len(verify_fixture(FIXTURE)) == 57


@pytest.mark.parametrize('key,value', [('APP_ENV', 'production'), ('RP_PHASE1F_SYNTHETIC', '0'),
    ('RP_PHASE1F_PROJECT', 'repopilot-local'), ('DATABASE_URL', 'postgresql+psycopg://host/other'),
    ('REDIS_URL', 'redis://other/0'), ('INVESTIGATION_PROVIDER', 'openai'),
    ('INVESTIGATION_REAL_ENABLED', 'true'), ('PATCH_LOCAL_MODEL_ENABLED', 'true')])
def test_guard_rejects_unsafe_environment(key, value):
    env = valid_env()
    env[key] = value
    with pytest.raises(RuntimeError, match='environment_rejected'):
        guard(env)


def test_guard_accepts_explicit_test_target():
    guard(valid_env())


def phase2d_env():
    env = valid_env()
    env.update(RP_PHASE1F_PROJECT='repopilot-p2d-fs-0123456789abcdef',
        DATABASE_URL='postgresql+psycopg://p2d_fixture:synthetic@postgres:5432/repopilot_p2d_fs_0123456789abcdef',
        RP_PHASE2D_MARKER='a' * 64, INVESTIGATION_PAID_BACKGROUND_ENABLED='false',
        INVESTIGATION_COUNT_EXTERNAL_ENABLED='false', PATCH_PROPOSALS_ENABLED='false',
        EMBEDDING_PROVIDER='disabled')
    return env


@pytest.mark.parametrize('field,value', [
    ('RP_PHASE2D_MARKER', 'invalid'), ('RP_PHASE1F_PROJECT', 'repopilot-local'),
    ('DATABASE_URL', 'postgresql+psycopg://p2d_fixture:synthetic@postgres/repopilot'),
    ('INVESTIGATION_PAID_BACKGROUND_ENABLED', 'true'), ('APP_ENV', 'production'),
])
def test_phase2d_guard_rejects_unsafe_targets_before_connecting(monkeypatch, field, value):
    import psycopg
    monkeypatch.setattr(psycopg, 'connect', lambda **_k: pytest.fail('unexpected database access'))
    env = phase2d_env()
    env[field] = value
    with pytest.raises(RuntimeError, match='environment_rejected'):
        guard(env)


@pytest.mark.parametrize('database_ok,broker_ok', [(True, True), (False, True), (True, False)])
def test_phase2d_guard_requires_matching_database_and_broker_markers(monkeypatch, database_ok, broker_ok):
    import psycopg
    from redis import Redis

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *_args): pass
        def execute(self, _sql): return self
        def fetchone(self):
            return ('repopilot_p2d_fs_0123456789abcdef', 'p2d_fixture',
                    'phase2d-fullstack:' + ('a' if database_ok else 'b') * 64)

    class Broker:
        def get(self, _key): return (b'a' if broker_ok else b'b') * 64
        def close(self): pass

    monkeypatch.setattr(psycopg, 'connect', lambda **_kwargs: Connection())
    monkeypatch.setattr(Redis, 'from_url', lambda *_args, **_kwargs: Broker())
    if database_ok and broker_ok:
        guard(phase2d_env())
    else:
        with pytest.raises(RuntimeError, match='environment_rejected'):
            guard(phase2d_env())


def test_source_pipeline_uses_fixture_without_network(monkeypatch):
    import socket
    def reject(*args, **kwargs):
        raise AssertionError('unexpected network')
    monkeypatch.setattr(socket.socket, 'connect', reject)
    fixture = FixtureGitHub(FIXTURE)
    plan = plan_snapshot(fixture, 'phase1f-a', REPO)
    assert plan.commit_sha == COMMIT and plan.files[0].blob_sha == BLOB
    collected = collect_source(fixture, 'phase1f-a', REPO, plan)
    assert len(collected.files) == 1 and collected.files[0].path == PATH
    assert any(chunk.symbol == 'calculate_total' for chunk in collected.files[0].chunks)


def test_wrong_identity_and_object_fail_closed():
    client = FixtureGitHub(FIXTURE)
    assert client.repositories('phase1f-b', 903) == []
    assert client.issue('phase1f-a', REPO, 2)['id'] == 991
    assert client.repository('phase1f-a', PROGRESS_REPO)['id'] == 904
    assert client.issues('phase1f-a', PROGRESS_REPO) == []
    with pytest.raises(GitHubFailure):
        client.repository('phase1f-b', REPO)
    with pytest.raises(GitHubFailure):
        client.repository('unknown', REPO)
    with pytest.raises(GitHubFailure):
        client.commit('phase1f-a', REPO, 'f' * 40)
    with pytest.raises(GitHubFailure):
        client.tree('phase1f-a', REPO, 'f' * 40)
    with pytest.raises(GitHubFailure):
        client.blob('phase1f-a', REPO, 'f' * 40, 57)
    with pytest.raises(GitHubFailure):
        client.issue('phase1f-a', REPO, 4)
    with pytest.raises(GitHubFailure):
        client.exchange_code('unknown', 'x' * 43)


def test_tampered_fixture_is_rejected(tmp_path):
    shutil.copytree(FIXTURE, tmp_path / 'fixture')
    (tmp_path / 'fixture' / 'synthetic-source' / PATH).write_bytes(b'tampered')
    with pytest.raises(RuntimeError, match='integrity_failure'):
        verify_fixture(tmp_path / 'fixture')


def test_external_http_targets_fail_closed():
    from evaluation.phase1f_fixture import require_local_http
    for host in ('api.github.com', 'github.com', 'api.openai.com', 'example.net'):
        with pytest.raises(RuntimeError, match='external_http_blocked'):
            require_local_http(host)
    require_local_http('api')


def test_production_bootstrap_import_rejected_in_subprocess():
    import os
    import subprocess
    import sys
    env = dict(os.environ, APP_ENV='production', RP_PHASE1F_SYNTHETIC='1')
    result = subprocess.run([sys.executable, '-c', 'import evaluation.phase1f_bootstrap'],
                            env=env, capture_output=True, timeout=5)
    assert result.returncode != 0
    assert b'phase1f_fixture_environment_rejected' in result.stderr


def test_production_index_checkpoint_import_is_rejected():
    import subprocess
    import sys
    env = dict(os.environ, APP_ENV='production', RP_PHASE1F_SYNTHETIC='1', RP_PHASE2D_PAUSE_INDEX='1')
    result = subprocess.run([sys.executable, '-c', 'import evaluation.phase2d_index_worker'],
                            env=env, capture_output=True, timeout=5)
    assert result.returncode != 0
    assert b'phase1f_fixture_environment_rejected' in result.stderr

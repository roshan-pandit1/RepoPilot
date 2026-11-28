import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
from celery import Celery
from redis import Redis
from sqlalchemy import select

from app.domain.models import InvestigationJob, InvestigationOutbox
from app.workers.dispatcher import dispatch_once
from app.workers.tasks import process_investigation
from app.core.config import get_settings
from test_auth_enrollment import github_auth  # noqa: F401
from test_investigation_jobs import setup_issue, submit
from test_p17_celery_race import p17_guard  # noqa: F401
from evaluation.phase2d_macos_sandbox import recovery_command


def _recovery_environment(tmp_path, queue):
    """Do not pass the developer's unrelated credentials to test children."""
    database = os.environ['P17_DATABASE_URL']
    redis = os.environ['P17_REDIS_URL']
    return {
        'PATH': os.defpath, 'HOME': str(tmp_path), 'TMPDIR': str(tmp_path),
        'PYTHONPATH': str(Path(__file__).resolve().parents[1]),
        'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUNBUFFERED': '1',
        'APP_ENV': 'test', 'P17_RUN': '1', 'P17_QUEUE': queue,
        'P17_DATABASE_URL': database, 'DATABASE_URL': database,
        'P17_REDIS_URL': redis, 'REDIS_URL': redis,
        'P17_MARKER': os.environ['P17_MARKER'],
        'GITHUB_APP_ID': '123', 'GITHUB_OAUTH_ENABLED': 'true',
        'GITHUB_CLIENT_ID': 'fixture', 'GITHUB_CLIENT_SECRET': 'fixture-secret',
        'GITHUB_TOKEN_ENCRYPTION_KEY': get_settings().github_token_encryption_key.get_secret_value(),
        'GITHUB_WEBHOOK_SECRET': 'phase2d-test-' + 'x' * 40,
        'GITHUB_CALLBACK_URL': 'http://localhost:3000/api/auth/callback',
        'WEB_ORIGIN': 'http://localhost:3000', 'INVESTIGATION_PROVIDER': 'mock',
        'INVESTIGATION_REAL_ENABLED': 'false', 'INVESTIGATION_PAID_BACKGROUND_ENABLED': 'false',
        'INVESTIGATION_COUNT_EXTERNAL_ENABLED': 'false', 'PATCH_LOCAL_MODEL_ENABLED': 'false',
    }


def test_recovery_child_rejects_mismatched_targets_before_connecting(monkeypatch):
    from evaluation.p2c_recovery_guard import guard

    monkeypatch.setenv('DATABASE_URL', 'postgresql+psycopg://fixture@127.0.0.1:5433/safe')
    monkeypatch.setenv('P17_DATABASE_URL', 'postgresql+psycopg://fixture@127.0.0.1:5433/other')
    with pytest.raises(RuntimeError, match='unsafe recovery test target'):
        guard()


def test_recovery_environment_excludes_unrelated_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv('P17_DATABASE_URL', 'postgresql+psycopg://fixture@127.0.0.1:15432/fixture')
    monkeypatch.setenv('P17_REDIS_URL', 'redis://127.0.0.1:16379/0')
    monkeypatch.setenv('P17_MARKER', 'fixture-marker')
    monkeypatch.setenv('OPENAI_API_KEY', 'unrelated-fixture-secret')
    monkeypatch.setenv('GITHUB_TOKEN', 'unrelated-fixture-token')
    env = _recovery_environment(tmp_path, 'p17_race_fixture')
    assert 'OPENAI_API_KEY' not in env
    assert 'GITHUB_TOKEN' not in env
    assert env['APP_ENV'] == 'test'
    assert env['DATABASE_URL'] == env['P17_DATABASE_URL']
    assert env['REDIS_URL'] == env['P17_REDIS_URL']


@pytest.mark.usefixtures('p17_guard')
def test_recovery_sandbox_allows_only_owned_test_ports(tmp_path):
    import errno
    import json
    from urllib.parse import urlsplit
    from sqlalchemy.engine import make_url

    env = _recovery_environment(tmp_path, 'p17_race_' + uuid4().hex)
    db_port = make_url(env['DATABASE_URL']).port
    redis_port = urlsplit(env['REDIS_URL']).port
    listener = socket.socket()
    try:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        denied_port = listener.getsockname()[1]
        assert denied_port not in (db_port, redis_port)
        program = '''
import json, socket, sys
out = []
for value in sys.argv[1:]:
    sock = socket.socket()
    sock.settimeout(2)
    out.append(sock.connect_ex(('127.0.0.1', int(value))))
    sock.close()
print(json.dumps(out))
'''
        command = [sys.executable, '-c', program, str(db_port), str(redis_port), str(denied_port)]
        result = subprocess.run(recovery_command(command, env), env=env, capture_output=True,
                                text=True, timeout=10, check=False)
        assert result.returncode == 0
        statuses = json.loads(result.stdout)
        assert statuses[:2] == [0, 0] and statuses[2] in (errno.EPERM, errno.EACCES)
    finally:
        listener.close()


@pytest.mark.usefixtures('p17_guard')
def test_dispatcher_killed_after_broker_publish_rolls_back_and_replays(request, tmp_path):
    client = request.getfixturevalue('client')
    factory = request.getfixturevalue('factory')
    github = request.getfixturevalue('github_auth')
    setup_issue(client, github, factory)
    job_id = submit(client)
    queue = 'p17_race_' + uuid4().hex
    marker = tmp_path / 'after-publish'
    env = {**_recovery_environment(tmp_path, queue), 'RECOVERY_QUEUE': queue,
           'RECOVERY_SIGNAL': str(marker)}
    child = subprocess.Popen(recovery_command([sys.executable, '-m', 'evaluation.p2c_recovery_dispatch'], env),
                             env=env, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    broker = Redis.from_url(os.environ['P17_REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)
    try:
        deadline = time.monotonic() + 20
        while not marker.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(.05)
        assert marker.exists(), 'dispatcher did not reach its post-publication checkpoint'
        os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=5)
        assert broker.llen(queue) == 1
        with factory() as db:
            event = db.get(InvestigationOutbox, job_id)
            assert event.status == 'pending' and event.attempts == 0
        sender = Celery('fault-replay', broker=os.environ['P17_REDIS_URL'])
        try:
            dispatch_once(factory, lambda _: None, lambda _: None, lambda _: None, lambda _: None,
                          lambda value: sender.send_task('investigate_issue', args=[value], task_id=value, queue=queue, retry=False))
        finally:
            sender.close()
        assert broker.llen(queue) == 2
        process_investigation(job_id, factory, github)
        process_investigation(job_id, factory, github)
        with factory() as db:
            assert db.get(InvestigationJob, job_id).status == 'completed'
            assert db.get(InvestigationJob, job_id).attempts == 1
            assert db.get(InvestigationOutbox, job_id).status == 'processed'
            assert len(db.scalars(select(InvestigationJob)).all()) == 1
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=5)
        assert broker.get('p17:disposable-marker') == os.environ['P17_MARKER'].encode()
        broker.delete(queue)
        broker.close()

@pytest.mark.usefixtures('p17_guard')
def test_celery_worker_killed_before_and_after_commit_recovers(request, tmp_path):
    from datetime import timedelta
    from app.domain.models import now
    client = request.getfixturevalue('client')
    factory = request.getfixturevalue('factory')
    github = request.getfixturevalue('github_auth')
    setup_issue(client, github, factory)
    queue = 'p17_race_' + uuid4().hex
    sender = Celery('fault-sender', broker=os.environ['P17_REDIS_URL'])
    children = []
    logs = {}

    def worker(mode, marker):
        env = {**_recovery_environment(tmp_path, queue), 'RECOVERY_MODE': mode,
               'RECOVERY_SIGNAL': str(marker)}
        log_path = tmp_path / (mode + uuid4().hex + '.log')
        log = open(log_path, 'wb')
        command = [sys.executable, '-m', 'celery', '-A', 'evaluation.p2c_recovery_worker:celery',
                   'worker', '--pool=solo', '--concurrency=1', '-Q', queue,
                   '--loglevel=INFO', '--without-gossip', '--without-mingle']
        proc = subprocess.Popen(recovery_command(command, env),
                                env=env, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)
        log.close()
        children.append(proc)
        logs[proc.pid] = log_path
        return proc

    def wait_for(predicate):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.05)
        raise AssertionError('timed out awaiting owned worker checkpoint')

    def send(job_id):
        sender.send_task('p2c_recovery_investigation', args=[job_id], task_id=job_id, queue=queue, retry=False)

    def kill(proc):
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)

    def state(job_id):
        with factory() as db:
            job, event = db.get(InvestigationJob, job_id), db.get(InvestigationOutbox, job_id)
            return job.status, job.attempts, event.status

    try:
        first = submit(client)
        before = tmp_path / 'before'
        a = worker('before', before)
        send(first)
        wait_for(lambda: before.exists() or a.poll() is not None or state(first)[0] in ('cancelled', 'failed', 'completed'))
        assert before.exists(), f'worker exited before checkpoint: {state(first)}'
        kill(a)
        assert state(first) == ('running', 1, 'pending')
        # Simulate elapsed lease time without waiting four minutes.
        with factory.begin() as db:
            db.get(InvestigationJob, first).lease_expires_at = now() - timedelta(seconds=1)
        b = worker('normal', tmp_path / 'normal')
        send(first)
        wait_for(lambda: state(first) == ('completed', 2, 'processed') or b.poll() is not None)
        assert state(first) == ('completed', 2, 'processed')
        kill(b)

        second = submit(client)
        after = tmp_path / 'after'
        c = worker('after', after)
        send(second)
        wait_for(lambda: after.exists() or c.poll() is not None)
        assert after.exists(), 'worker exited before commit checkpoint'
        assert state(second) == ('completed', 1, 'processed')
        kill(c)
        d = worker('normal', tmp_path / 'normal2')
        send(second)
        needle = f'Task p2c_recovery_investigation[{second}] succeeded'.encode()
        wait_for(lambda: needle in logs[d.pid].read_bytes() or d.poll() is not None)
        assert needle in logs[d.pid].read_bytes()
        assert d.poll() is None and state(second) == ('completed', 1, 'processed')
    finally:
        for child in children:
            kill(child)
        sender.close()
        broker = Redis.from_url(os.environ['P17_REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)
        try:
            assert broker.get('p17:disposable-marker') == os.environ['P17_MARKER'].encode()
            broker.delete(queue)
        finally:
            broker.close()


@pytest.mark.usefixtures('p17_guard')
def test_production_dispatcher_recovers_after_natural_investigation_lease_expiry(request, tmp_path):
    """No task is manually resent and no lease or retry timestamp is modified."""
    client = request.getfixturevalue('client')
    factory = request.getfixturevalue('factory')
    github = request.getfixturevalue('github_auth')
    setup_issue(client, github, factory)
    job_id = submit(client)
    queue = 'p17_race_' + uuid4().hex  # Guard identity; broker itself is disposable.
    marker = tmp_path / 'claimed'
    env = {**_recovery_environment(tmp_path, queue), 'RECOVERY_DISPATCH_MODE': 'normal',
           'RECOVERY_SIGNAL': str(marker)}
    children = []

    def start(command, name, mode=None):
        child_env = {**env, **({'RECOVERY_MODE': mode} if mode else {})}
        with (tmp_path / (name + '.log')).open('wb') as log:
            proc = subprocess.Popen(recovery_command(command, child_env), env=child_env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        children.append(proc)
        return proc

    def until(predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.2)
        raise AssertionError('timed out waiting for natural investigation recovery')

    def state():
        with factory() as db:
            job, event = db.get(InvestigationJob, job_id), db.get(InvestigationOutbox, job_id)
            return (job.status, job.attempts, job.lease_expires_at, job.updated_at,
                    event.status, event.attempts)

    def stop(proc, sig=signal.SIGTERM):
        if proc.poll() is None:
            os.killpg(proc.pid, sig)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)

    try:
        first = start([sys.executable, '-m', 'celery', '-A',
                       'evaluation.phase2d_recovery_worker:celery', 'worker', '--pool=solo',
                       '--concurrency=1', '-Q', queue, '--loglevel=INFO',
                       '--without-gossip', '--without-mingle'], 'first', 'before')
        dispatcher = start([sys.executable, '-m', 'evaluation.phase2d_dispatcher_checkpoint'], 'dispatcher')
        until(lambda: marker.exists() or first.poll() is not None or dispatcher.poll() is not None, 40)
        assert marker.exists() and first.poll() is None and dispatcher.poll() is None
        before = state()
        assert before[0] == 'running' and before[1] == 1 and before[4] == 'pending'
        original_expiry = before[2]
        assert original_expiry is not None
        stop(first, signal.SIGKILL)
        second = start([sys.executable, '-m', 'celery', '-A',
                        'evaluation.phase2d_recovery_worker:celery', 'worker', '--pool=solo',
                        '--concurrency=1', '-Q', queue, '--loglevel=INFO',
                        '--without-gossip', '--without-mingle'], 'second', 'normal')
        until(lambda: state()[0] in ('completed', 'failed', 'cancelled')
              or second.poll() is not None or dispatcher.poll() is not None, 360)
        after = state()
        assert second.poll() is None and dispatcher.poll() is None
        assert after[0] == 'completed' and after[1] == 2 and after[4] == 'processed'
        assert after[3] >= original_expiry and after[5] >= 2
    finally:
        for proc in reversed(children):
            stop(proc)


@pytest.mark.usefixtures('p17_guard')
def test_production_dispatcher_restart_recovers_undelivered_investigation(request, tmp_path):
    client = request.getfixturevalue('client')
    factory = request.getfixturevalue('factory')
    github = request.getfixturevalue('github_auth')
    setup_issue(client, github, factory)
    job_id = submit(client)
    queue = 'p17_race_' + uuid4().hex
    env = {**_recovery_environment(tmp_path, queue), 'RECOVERY_DISPATCH_MODE': 'normal',
           'RECOVERY_MODE': 'normal', 'RECOVERY_SIGNAL': str(tmp_path / 'signal')}
    children = []

    def start(command, name):
        with (tmp_path / (name + '.log')).open('wb') as log:
            proc = subprocess.Popen(recovery_command(command, env), env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        children.append(proc)
        return proc

    def stop(proc, sig=signal.SIGTERM):
        if proc.poll() is None:
            os.killpg(proc.pid, sig)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)

    try:
        # Kill the newly launched production entrypoint before it can dispatch.
        first = start([sys.executable, '-m', 'evaluation.phase2d_dispatcher_checkpoint'], 'dispatcher-before')
        stop(first, signal.SIGKILL)
        broker = Redis.from_url(os.environ['P17_REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)
        try:
            queued = broker.llen(queue)
            assert queued == 0
        finally:
            broker.close()
        with factory() as db:
            assert db.get(InvestigationJob, job_id).status == 'queued'
            assert db.get(InvestigationOutbox, job_id).status == 'pending'
        dispatcher = start([sys.executable, '-m', 'evaluation.phase2d_dispatcher_checkpoint'], 'dispatcher-after')
        worker = start([sys.executable, '-m', 'celery', '-A',
                        'evaluation.phase2d_recovery_worker:celery', 'worker', '--pool=solo',
                        '--concurrency=1', '-Q', queue, '--loglevel=INFO',
                        '--without-gossip', '--without-mingle'], 'worker')
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            with factory() as db:
                job, event = db.get(InvestigationJob, job_id), db.get(InvestigationOutbox, job_id)
                observed = (job.status, job.attempts, event.status)
            if observed[0] in ('completed', 'failed', 'cancelled'):
                break
            assert dispatcher.poll() is None and worker.poll() is None
            time.sleep(.2)
        assert observed == ('completed', 1, 'processed')
    finally:
        for proc in reversed(children):
            stop(proc)


@pytest.mark.usefixtures('p17_guard')
def test_production_dispatcher_recovers_after_publish_before_commit(request, tmp_path):
    """Redis may contain duplicates when publication precedes DB commit."""
    client = request.getfixturevalue('client')
    factory = request.getfixturevalue('factory')
    github = request.getfixturevalue('github_auth')
    setup_issue(client, github, factory)
    job_id = submit(client)
    marker = tmp_path / 'published'
    queue = 'p17_race_' + uuid4().hex
    env = {**_recovery_environment(tmp_path, queue), 'RECOVERY_DISPATCH_MODE': 'normal',
           'RECOVERY_MODE': 'normal', 'RECOVERY_SIGNAL': str(marker)}
    children = []
    broker = Redis.from_url(os.environ['P17_REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)

    def start(command, name, mode='normal'):
        child_env = {**env, 'RECOVERY_DISPATCH_MODE': mode}
        with (tmp_path / (name + '.log')).open('wb') as log:
            proc = subprocess.Popen(recovery_command(command, child_env), env=child_env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        children.append(proc)
        return proc

    def until(predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.2)
        raise AssertionError('timed out waiting for dispatcher recovery')

    def stop(proc, sig=signal.SIGTERM):
        if proc.poll() is None:
            os.killpg(proc.pid, sig)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)

    def state():
        with factory() as db:
            job, event = db.get(InvestigationJob, job_id), db.get(InvestigationOutbox, job_id)
            return job.status, job.attempts, event.status, event.attempts

    try:
        first = start([sys.executable, '-m', 'evaluation.phase2d_dispatcher_checkpoint'], 'first', 'checkpoint')
        until(lambda: marker.exists() or first.poll() is not None, 40)
        assert marker.exists() and first.poll() is None
        stop(first, signal.SIGKILL)
        queued = broker.llen(queue)
        assert queued == 1 and state() == ('queued', 0, 'pending', 0)
        dispatcher = start([sys.executable, '-m', 'evaluation.phase2d_dispatcher_checkpoint'], 'dispatcher')
        until(lambda: broker.llen(queue) >= 2 or dispatcher.poll() is not None, 40)
        queued = broker.llen(queue)
        assert queued >= 2 and dispatcher.poll() is None
        worker = start([sys.executable, '-m', 'celery', '-A',
                        'evaluation.phase2d_recovery_worker:celery', 'worker', '--pool=solo',
                        '--concurrency=1', '-Q', queue, '--loglevel=INFO',
                        '--without-gossip', '--without-mingle'], 'worker')
        receipt = f'Task investigate_issue[{job_id}] received'.encode()
        until(lambda: (tmp_path / 'worker.log').read_bytes().count(receipt) >= 2
              or worker.poll() is not None, 60)
        assert worker.poll() is None and (tmp_path / 'worker.log').read_bytes().count(receipt) >= 2
        until(lambda: state()[0] in ('completed', 'failed', 'cancelled'), 30)
        result = state()
        assert result[:3] == ('completed', 1, 'processed') and result[3] >= 1
    finally:
        for proc in reversed(children):
            stop(proc)
        broker.close()


@pytest.mark.usefixtures('p17_guard')
def test_real_investigation_stale_worker_cannot_replace_newer_result(request, tmp_path):
    """The first worker remains alive until the second completes after natural expiry."""
    from app.domain.models import InvestigationEvidenceManifest

    client = request.getfixturevalue('client')
    factory = request.getfixturevalue('factory')
    github = request.getfixturevalue('github_auth')
    setup_issue(client, github, factory)
    job_id = submit(client)
    marker, release = tmp_path / 'claimed', tmp_path / 'release'
    queue = 'p17_race_' + uuid4().hex
    env = {**_recovery_environment(tmp_path, queue), 'RECOVERY_DISPATCH_MODE': 'normal',
           'RECOVERY_SIGNAL': str(marker), 'RECOVERY_RELEASE': str(release)}
    children = []

    def start(command, name, mode=None):
        child_env = {**env, **({'RECOVERY_MODE': mode} if mode else {})}
        with (tmp_path / (name + '.log')).open('wb') as log:
            proc = subprocess.Popen(recovery_command(command, child_env), env=child_env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        children.append(proc)
        return proc

    def until(predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.2)
        raise AssertionError('timed out waiting for the stale-worker test')

    def state():
        with factory() as db:
            job, event = db.get(InvestigationJob, job_id), db.get(InvestigationOutbox, job_id)
            manifest = db.get(InvestigationEvidenceManifest, job_id)
            return (job.status, job.attempts, job.lease_expires_at, job.updated_at,
                    job.snapshot_id, event.status, manifest.digest if manifest else None)

    def stop(proc):
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)

    worker_command = [sys.executable, '-m', 'celery', '-A',
                      'evaluation.phase2d_recovery_worker:celery', 'worker', '--pool=solo',
                      '--concurrency=1', '-Q', queue, '--loglevel=INFO',
                      '--without-gossip', '--without-mingle']
    try:
        first = start(worker_command, 'first', 'stale')
        dispatcher = start([sys.executable, '-m', 'evaluation.phase2d_dispatcher_checkpoint'], 'dispatcher')
        until(lambda: marker.exists() or first.poll() is not None or dispatcher.poll() is not None, 40)
        assert marker.exists() and first.poll() is None and dispatcher.poll() is None
        original_expiry = state()[2]
        assert original_expiry is not None and state()[1] == 1
        second = start(worker_command, 'second', 'normal')
        until(lambda: state()[0] in ('completed', 'failed', 'cancelled')
              or first.poll() is not None or second.poll() is not None or dispatcher.poll() is not None, 360)
        accepted = state()
        assert first.poll() is None and second.poll() is None and dispatcher.poll() is None
        assert accepted[0] == 'completed' and accepted[1] == 2 and accepted[3] >= original_expiry
        assert accepted[5] == 'processed' and accepted[6] is not None
        release.touch(mode=0o600)
        receipt = f'Task investigate_issue[{job_id}] succeeded'.encode()
        until(lambda: receipt in (tmp_path / 'first.log').read_bytes() or first.poll() is not None, 40)
        assert receipt in (tmp_path / 'first.log').read_bytes() and first.poll() is None
        assert state() == accepted
    finally:
        for proc in reversed(children):
            stop(proc)

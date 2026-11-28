import os
import signal
import subprocess
import sys
import time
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

def test_recovery_child_rejects_mismatched_targets_before_connecting(monkeypatch):
    from evaluation.p2c_recovery_guard import guard

    monkeypatch.setenv('DATABASE_URL', 'postgresql+psycopg://fixture@127.0.0.1:5433/safe')
    monkeypatch.setenv('P17_DATABASE_URL', 'postgresql+psycopg://fixture@127.0.0.1:5433/other')
    with pytest.raises(RuntimeError, match='unsafe recovery test target'):
        guard()

@pytest.mark.usefixtures('p17_guard')
def test_dispatcher_killed_after_broker_publish_rolls_back_and_replays(request, tmp_path):
    client = request.getfixturevalue('client')
    factory = request.getfixturevalue('factory')
    github = request.getfixturevalue('github_auth')
    setup_issue(client, github, factory)
    job_id = submit(client)
    queue = 'p17_race_' + uuid4().hex
    marker = tmp_path / 'after-publish'
    env = {**os.environ, 'RECOVERY_QUEUE': queue, 'RECOVERY_SIGNAL': str(marker),
           'P17_RUN': '1', 'P17_QUEUE': queue, 'APP_ENV': 'test',
           'DATABASE_URL': os.environ['P17_DATABASE_URL'], 'REDIS_URL': os.environ['P17_REDIS_URL']}
    child = subprocess.Popen([sys.executable, '-m', 'evaluation.p2c_recovery_dispatch'], env=env, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        env = {**os.environ, 'DATABASE_URL': os.environ['P17_DATABASE_URL'],
               'REDIS_URL': os.environ['P17_REDIS_URL'], 'RECOVERY_MODE': mode,
               'GITHUB_APP_ID': '123', 'APP_ENV': 'test', 'P17_RUN': '1', 'P17_QUEUE': queue,
               'RECOVERY_SIGNAL': str(marker), 'GITHUB_TOKEN_ENCRYPTION_KEY':
                   get_settings().github_token_encryption_key.get_secret_value()}
        log_path = tmp_path / (mode + uuid4().hex + '.log')
        log = open(log_path, 'wb')
        proc = subprocess.Popen([sys.executable, '-m', 'celery', '-A', 'evaluation.p2c_recovery_worker:celery',
                                 'worker', '--pool=solo', '--concurrency=1', '-Q', queue,
                                 '--loglevel=INFO', '--without-gossip', '--without-mingle'],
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
    env = {**os.environ, 'DATABASE_URL': os.environ['P17_DATABASE_URL'],
           'REDIS_URL': os.environ['P17_REDIS_URL'], 'GITHUB_APP_ID': '123',
           'APP_ENV': 'test', 'P17_RUN': '1', 'P17_QUEUE': queue,
           'RECOVERY_SIGNAL': str(marker), 'GITHUB_TOKEN_ENCRYPTION_KEY':
               get_settings().github_token_encryption_key.get_secret_value(),
           'INVESTIGATION_REAL_ENABLED': 'false', 'PATCH_LOCAL_MODEL_ENABLED': 'false'}
    children = []

    def start(command, name, mode=None):
        child_env = {**env, **({'RECOVERY_MODE': mode} if mode else {})}
        with (tmp_path / (name + '.log')).open('wb') as log:
            proc = subprocess.Popen(command, env=child_env, stdin=subprocess.DEVNULL,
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
                       '--concurrency=1', '-Q', 'celery', '--loglevel=INFO',
                       '--without-gossip', '--without-mingle'], 'first', 'before')
        dispatcher = start([sys.executable, '-m', 'app.workers.dispatcher'], 'dispatcher')
        until(lambda: marker.exists() or first.poll() is not None or dispatcher.poll() is not None, 40)
        assert marker.exists() and first.poll() is None and dispatcher.poll() is None
        before = state()
        assert before[0] == 'running' and before[1] == 1 and before[4] == 'pending'
        original_expiry = before[2]
        assert original_expiry is not None
        stop(first, signal.SIGKILL)
        second = start([sys.executable, '-m', 'celery', '-A',
                        'evaluation.phase2d_recovery_worker:celery', 'worker', '--pool=solo',
                        '--concurrency=1', '-Q', 'celery', '--loglevel=INFO',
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
    env = {**os.environ, 'DATABASE_URL': os.environ['P17_DATABASE_URL'],
           'REDIS_URL': os.environ['P17_REDIS_URL'], 'GITHUB_APP_ID': '123',
           'APP_ENV': 'test', 'P17_RUN': '1', 'P17_QUEUE': queue,
           'RECOVERY_MODE': 'normal', 'RECOVERY_SIGNAL': str(tmp_path / 'signal'),
           'GITHUB_TOKEN_ENCRYPTION_KEY': get_settings().github_token_encryption_key.get_secret_value(),
           'INVESTIGATION_REAL_ENABLED': 'false', 'PATCH_LOCAL_MODEL_ENABLED': 'false'}
    children = []

    def start(command, name):
        with (tmp_path / (name + '.log')).open('wb') as log:
            proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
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
        first = start([sys.executable, '-m', 'app.workers.dispatcher'], 'dispatcher-before')
        stop(first, signal.SIGKILL)
        broker = Redis.from_url(os.environ['P17_REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)
        try:
            assert broker.llen('celery') == 0
        finally:
            broker.close()
        with factory() as db:
            assert db.get(InvestigationJob, job_id).status == 'queued'
            assert db.get(InvestigationOutbox, job_id).status == 'pending'
        dispatcher = start([sys.executable, '-m', 'app.workers.dispatcher'], 'dispatcher-after')
        worker = start([sys.executable, '-m', 'celery', '-A',
                        'evaluation.phase2d_recovery_worker:celery', 'worker', '--pool=solo',
                        '--concurrency=1', '-Q', 'celery', '--loglevel=INFO',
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

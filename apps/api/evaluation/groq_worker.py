"""Interactive, single-process Groq worker for a private exact_function run.

Launch via groq-worker.zsh. No operator approval, broker publish or provider
request is performed by this launcher. Only the existing report task can send.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import logging
import os
from pathlib import Path
import re
import resource
import signal
import stat
import sys
import termios
from uuid import UUID

API = Path(__file__).resolve().parents[1]
KEY = "GROQ_API_KEY"


def require(condition):
    if not condition:
        raise ValueError("Worker preflight failed")


def private(path, kind=stat.S_ISREG):
    info = path.lstat()
    require(path.is_absolute() and path.resolve() == path and kind(info.st_mode)
            and info.st_uid == os.getuid() and not info.st_mode & 0o077)
    if kind is stat.S_ISREG:
        require(info.st_nlink == 1 and info.st_size <= 65536)
    return path


def read(path):
    return json.loads(private(path).read_bytes())


def digest(path):
    return sha256(private(path).read_bytes()).hexdigest()


def now():
    return datetime.now(timezone.utc)


def check_rotation(run, job, fingerprint=None):
    """A retired run stays closed. A replacement run pins its private denylist."""
    require(not os.path.lexists(run / "binding-retired.json"))
    path = run / "retired-keys.json"
    if "retired_keys_sha256" not in job:
        require(not os.path.lexists(path))
        return
    raw = private(path).read_bytes()
    require(sha256(raw).hexdigest() == job["retired_keys_sha256"])
    retired = json.loads(raw)
    require(isinstance(retired, list) and retired)
    for item in retired:
        require(isinstance(item, str) and re.fullmatch("[0-9a-f]{64}", item))
        require(fingerprint is None or not compare_digest(fingerprint, item))


def identity(run):
    private(run, stat.S_ISDIR)
    require(not run.is_relative_to(API.parents[1]))
    preview = private(run / "preview", stat.S_ISDIR)
    job = read(preview / "held.json")
    check_rotation(run, job)
    review = read(preview / "manifest.json")
    require(job["database"] == run.name and job["job_status"] == "held" and job["attempts"] == 0
            and review["fixture_id"] == "exact_function" and review["provider"] == "groq"
            and review["model"] == "openai/gpt-oss-120b"
            and job["job_id"] == str(UUID(job["job_id"])) == review["report_job_id"]
            and job["experiment_id"] == review["experiment_id"]
            and job["manifest_sha256"] == digest(preview / "manifest.json")
            and job["request_sha256"] == review["request_sha256"] == digest(preview / "request.json")
            and now() < min(datetime.fromisoformat(job[k]) for k in ("experiment_expires_at", "session_expires_at")))
    return job, review


def prompt():
    # getpass can fall back to echoed input on non-terminals. Refuse that path.
    require(os.isatty(0) and os.isatty(2) and os.tcgetpgrp(0) == os.getpgrp())
    original = termios.tcgetattr(0)
    hidden = original[:]
    hidden[3] = (hidden[3] | termios.ICANON) & ~(termios.ECHO | termios.ECHONL)
    def abort(signum, frame):
        raise KeyboardInterrupt

    previous = {sig: signal.signal(sig, abort) for sig in
                (signal.SIGTERM, signal.SIGHUP, signal.SIGTSTP, signal.SIGALRM)}
    signal.alarm(90)
    try:
        termios.tcsetattr(0, termios.TCSAFLUSH, hidden)
        require(not termios.tcgetattr(0)[3] & termios.ECHO)
        print("Groq key for this worker only (hidden): ", end="", file=sys.stderr, flush=True)
        raw = os.read(0, 206)
        require(raw.endswith(b"\n") and len(raw) <= 205)
        return raw[:-1].decode("ascii")
    finally:
        signal.alarm(0)
        termios.tcsetattr(0, termios.TCSAFLUSH, original)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        print(file=sys.stderr, flush=True)


@contextmanager
def credential():
    from app.modules.investigation.groq_provider import worker_secret

    require(KEY not in os.environ)
    try:
        os.environ[KEY] = prompt()
        yield sha256(worker_secret().get_secret_value().encode()).hexdigest()
    finally:
        os.environ.pop(KEY, None)


def prevent_children(event, args):
    if KEY in os.environ and event in ("subprocess.Popen", "os.fork", "os.forkpty",
                                       "os.posix_spawn", "os.exec", "os.system"):
        raise PermissionError("Child processes disabled in credential scope")


def configure(run, job, serve):
    # Use an empty environment from the zsh exec, never an inherited shared .env.
    require(not (API / ".env").exists() and KEY not in os.environ)
    os.environ.update(APP_ENV="test", DATABASE_URL="sqlite://", REDIS_URL="memory://",
                      GITHUB_WEBHOOK_SECRET="offline-credential-check-" + "x" * 32)
    if not serve:
        return
    settings = read(run / "private-fixture-env.json")
    # No arbitrary environment entries, CLI configuration or broker URL from the file.
    for name in ("DATABASE_URL", "PGPASSFILE", "GITHUB_TOKEN_ENCRYPTION_KEY", "GITHUB_WEBHOOK_SECRET",
                 "GITHUB_APP_ID", "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET", "GITHUB_CALLBACK_URL", "WEB_ORIGIN"):
        os.environ[name] = settings[name]
    private(run / "pgpass")
    require(settings["PGPASSFILE"] == str(run / "pgpass") and settings["INVESTIGATION_EXPERIMENT_ID"] == job["experiment_id"])
    broker = private(run / "groq.sock", stat.S_ISSOCK)
    grant = private(run / "groq-grant.json")
    os.environ.update(INVESTIGATION_PROVIDER="groq", INVESTIGATION_REAL_ENABLED="true",
                      INVESTIGATION_EXPERIMENT_ID=job["experiment_id"], REPOPILOT_GROQ_REVIEW=str(grant),
                      INVESTIGATION_PAID_BACKGROUND_ENABLED="false", INVESTIGATION_COUNT_EXTERNAL_ENABLED="false",
                      EMBEDDING_PROVIDER="disabled", EMBEDDING_ALLOW_PAID="false",
                      GITHUB_OAUTH_ENABLED="true", REDIS_URL="redis+socket://" + str(broker))


def reviewed_terms(run, job, grant):
    # The operator reviews dashboard evidence. Bind the exact reviewed records
    # to the existing approval protocol. No inference about plan from a key.
    check_rotation(run, job, grant["key_sha256"])
    for name in ("project", "free_terms", "privacy_review", "approval"):
        require(digest(run / (name + ".json")) == grant[name + "_sha256"])
    project = read(run / "project.json")
    privacy = read(run / "privacy_review.json")
    terms = read(run / "free_terms.json")
    bound = run / "preview" / "input-bound.json"
    proof = read(bound)
    require(project["key_project_confirmed"] is True and project["model_allowed"] is True
            and privacy["inference_zdr"] is True and terms["free_only"] is True
            and terms["paid_conversion"] is False and terms["quota_verified"] is True
            and terms["paid_fallback"] is False and terms["max_charge_microusd"] == 0
            and grant["input_bound_proof_sha256"] == digest(bound)
            and proof["request_sha256"] == job["request_sha256"]
            and proof["manifest_sha256"] == job["manifest_sha256"]
            and proof["job_id"] == job["job_id"]
            and proof["local_input_upper_bound"] == grant["input_upper_bound"]
            and compare_digest(private(run / "worker-key.sha256").read_text(), grant["key_sha256"]))


def check_release(run, job, review, *, sending):
    from sqlalchemy import select
    from app.domain.models import (InvestigationExecutorApproval, InvestigationExperiment,
                                   InvestigationReportOutbox, InvestigationUsageReservation)
    from app.evaluation.experiment_executor import isolated_port
    from app.evaluation.groq_approval import _binding, _check_config, _check_target, _private_record
    from app.evaluation.token_counting import _lock_access
    from app.infra.database import get_session_factory
    from app.modules.auth.session import utc

    grant = _private_record()
    reviewed_terms(run, job, grant)
    factory = get_session_factory()
    require(isolated_port(factory) and factory.kw["bind"].url.database == run.name)
    with factory() as db:
        _check_target(factory, db)
        task, session = _lock_access(db, job["job_id"], job["tenant_id"])
        exp = db.get(InvestigationExperiment, job["experiment_id"])
        _check_config(exp, task.tenant_id, False)
        approval = db.scalar(select(InvestigationExecutorApproval).where(
            InvestigationExecutorApproval.job_id == task.id))
        outbox = db.get(InvestigationReportOutbox, task.id)
        require(task.status == "queued" and task.attempts == 0 and not task.controlled_selection
                and task.snapshot_id == job["snapshot_id"] and task.user_id == job["user_id"]
                and outbox and outbox.status == "pending" and outbox.attempts == 0
                and approval and approval.experiment_id == exp.id and approval.tenant_id == task.tenant_id
                and approval.state == "ready" and approval.consumed_at is None and approval.mode == "actual"
                and approval.provider == "groq" and approval.model == review["model"]
                and approval.fixture_id == "exact_function" and approval.snapshot_id == task.snapshot_id
                and approval.request_sha256 == job["request_sha256"]
                and not db.scalar(select(InvestigationUsageReservation.id).where(
                    InvestigationUsageReservation.experiment_id == exp.id)))
        expiry = utc(approval.expires_at)
        require(now() < expiry <= min(utc(exp.expires_at), utc(session.expires_at)))
        binding, _, _ = _binding(db, task, review, expiry, False, sending=sending)
        require(compare_digest(approval.manifest_sha256, binding))
        return expiry


def _save_metrics(run, job_id, metrics):
    """Write bounded metadata only after credential cleanup. Never a raw response."""
    from app.modules.investigation.report_diagnostics import Rejection

    require(KEY not in os.environ and str(UUID(job_id)) == job_id)
    reason = metrics.rejection
    require(reason is None or type(reason) is Rejection)
    numbers = dict(transport_ns=metrics.transport_ns, input_tokens=metrics.input_tokens,
                   output_tokens=metrics.output_tokens, reasoning_tokens=metrics.reasoning_tokens)
    require(all(n is None or type(n) is int and n >= 0 for n in numbers.values()))
    payload = dict(job_id=job_id, validation_category=reason.value if reason else None, **numbers)
    with open(run / "worker-metrics.json", "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
        json.dump(payload, f, sort_keys=True)


def run_worker(run, job, review, serve):
    from celery import signals
    from celery.worker import state
    from celery.worker.worker import WorkController
    from app.modules.investigation.groq_provider import worker_secret
    from app.workers.tasks import celery, generate_mock_report
    from app.modules.investigation.report_diagnostics import capture_report_metrics

    require(not celery.conf.task_always_eager)
    queue = "groq-" + job["job_id"]
    celery.conf.update(worker_enable_remote_control=False, worker_send_task_events=False,
                       broker_connection_retry=False, broker_connection_retry_on_startup=False,
                       task_publish_retry=False, worker_prefetch_multiplier=1)
    celery.finalize()
    for name in list(celery.tasks):
        if name != generate_mock_report.name:
            del celery.tasks[name]
    require(set(celery.tasks) == {generate_mock_report.name})
    if serve:
        check_release(run, job, review, sending=False)
    else:
        require(celery.conf.broker_url == "memory://")
    ready_seen = False
    attempted = False

    def expire(signum, frame):
        raise SystemExit(1)

    def ready(consumer):
        nonlocal ready_seen
        require(not ready_seen and identity(run) == (job, review))
        check_rotation(run, job, key_digest)
        require(compare_digest(sha256(worker_secret().get_secret_value().encode()).hexdigest(), key_digest))
        if serve:
            expiry = check_release(run, job, review, sending=True)
            signal.alarm(max(1, int((expiry - now()).total_seconds())))
            print("Dedicated Groq worker ready for one approved report.", flush=True)
        else:
            path = run / "worker-key.sha256"
            if path.exists():
                require(compare_digest(private(path).read_text(), key_digest))
            else:
                with path.open("x", encoding="ascii") as stream:
                    stream.write(key_digest)
            state.should_stop = 0
        ready_seen = True

    def finished(**kwargs):
        nonlocal attempted
        attempted = True
        state.should_stop = 0

    worker = WorkController(app=celery, pool="solo", concurrency=1, queues=[queue],
                            without_gossip=True, without_mingle=True, without_heartbeat=True,
                            ready_callback=ready, use_eventloop=False)
    require(set(celery.amqp.queues.consume_from) == {queue})
    # Limit the one eligible task in this process to the reviewed ID, including
    # the broker envelope. Preserve the original task, lease and approval checks.
    original = generate_mock_report.run
    retry_limit = generate_mock_report.max_retries
    generate_mock_report.max_retries = 0

    metrics = None

    def bound(job_id):
        nonlocal metrics
        require(serve and ready_seen and not attempted and job_id == job["job_id"]
                and generate_mock_report.request.id == job_id and not generate_mock_report.request.retries)
        signal.alarm(0)
        with capture_report_metrics() as metrics:
            return original(job_id)

    generate_mock_report.run = bound
    signals.task_postrun.connect(finished, weak=False)
    handler = signal.signal(signal.SIGALRM, expire)
    try:
        with credential() as key_digest:
            check_rotation(run, job, key_digest)
            if serve:
                check_release(run, job, review, sending=True)
            worker.start()
            require(ready_seen and worker.exitcode in (None, 0) and serve == attempted)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, handler)
        generate_mock_report.run = original
        generate_mock_report.max_retries = retry_limit
        signals.task_postrun.disconnect(finished)
    require(KEY not in os.environ)
    if serve and metrics is not None:
        _save_metrics(run, job["job_id"], metrics)
    print("Worker stopped. Credential removed. " +
          ("Inspect the report ledger before any further action." if serve else
           "Credential format verified offline. Only its private fingerprint was bound. No dispatch."))


def main():
    require(__debug__ and sys.flags.isolated and len(sys.argv) == 3 and sys.argv[1] in ("--bind", "--serve"))
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.chdir(API)
    sys.path.insert(0, str(API))
    sys.addaudithook(prevent_children)
    logging.disable(logging.CRITICAL)
    run = Path(sys.argv[2])
    job, review = identity(run)
    serve = sys.argv[1] == "--serve"
    configure(run, job, serve)
    run_worker(run, job, review, serve)


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        print("Worker stopped. Check the private run, authorization, terminal and credential. No automatic retry.",
              file=sys.stderr)
        raise SystemExit(1) from None

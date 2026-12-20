"""No broker, database connection, account or real key required."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import select
import shutil
import signal
import subprocess
import sys
import time
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("zsh"),
                                reason="macOS interactive worker launcher")
LAUNCH = Path(__file__).resolve().parents[1] / "evaluation" / "groq-worker.zsh"


def write(path, value):
    raw = json.dumps(value).encode()
    path.write_bytes(raw)
    path.chmod(0o600)
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def run(tmp_path):
    run = tmp_path.resolve() / "repopilot_5b2b_0123456789abcdef"
    run.mkdir(mode=0o700)
    folder = run / "preview"
    folder.mkdir(mode=0o700)
    request = write(folder / "request.json", {})
    job, exp = str(uuid4()), str(uuid4())
    until = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    manifest = write(folder / "manifest.json", dict(
        fixture_id="exact_function", provider="groq", model="openai/gpt-oss-120b",
        report_job_id=job, experiment_id=exp, request_sha256=request))
    write(folder / "held.json", dict(database=run.name, job_status="held", attempts=0, job_id=job,
          experiment_id=exp, manifest_sha256=manifest, request_sha256=request, session_expires_at=until,
          experiment_expires_at=until))
    return run


def command(run, mode="--bind"):
    return ["/bin/zsh", "-fx", str(LAUNCH), sys.executable, mode, str(run)]


def interactive(run, entered, *, interrupt=False):
    import pty
    import termios

    args = command(run)
    pid, terminal = pty.fork()
    if pid == 0:
        os.execv(args[0], args)
    try:
        end = time.monotonic() + 15
        sent, output = False, b""
        while time.monotonic() < end:
            if select.select([terminal], [], [], 0.1)[0]:
                try:
                    chunk = os.read(terminal, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
                if b"(hidden): " in output and not sent:
                    assert not termios.tcgetattr(terminal)[3] & termios.ECHO
                    if interrupt:
                        os.kill(pid, signal.SIGTERM)
                    else:
                        os.write(terminal, entered + b"\n")
                    sent = True
        else:
            pytest.fail("Offline worker did not exit")
        child, status = os.waitpid(pid, 0)
        assert pid == child
        pid = None
        assert sent and entered not in output and hashlib.sha256(entered).hexdigest().encode() not in output
        assert termios.tcgetattr(terminal)[3] & termios.ECHO
        return os.waitstatus_to_exitcode(status), output
    finally:
        os.close(terminal)
        if pid is not None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


def test_rotated_binding_rejects_retired_key_and_preserves_both_records(run):
    previous = b"gsk_" + secrets.token_hex(28).encode()
    replacement = b"gsk_" + secrets.token_hex(28).encode()
    held = run / "preview/held.json"
    retired = run / "retired-keys.json"
    pinned = write(retired, [hashlib.sha256(previous).hexdigest()])
    write(held, json.loads(held.read_bytes()) | {"retired_keys_sha256": pinned})
    assert interactive(run, previous)[0] != 0
    assert not (run / "worker-key.sha256").exists()
    assert interactive(run, replacement)[0] == 0
    assert (run / "worker-key.sha256").read_text() == hashlib.sha256(replacement).hexdigest()
    assert hashlib.sha256(retired.read_bytes()).hexdigest() == pinned


def test_retirement_blocks_preflight_before_prompt(run):
    from evaluation.groq_worker import identity

    identity(run)
    write(run / "binding-retired.json", {})
    with pytest.raises(ValueError):
        identity(run)


def test_offline_worker_binds_fingerprint_only_and_refuses_replacement(run):
    synthetic = b"gsk_" + secrets.token_hex(28).encode()
    status, output = interactive(run, synthetic)
    assert status == 0 and b"Credential removed" in output and b"No dispatch" in output
    target = run / "worker-key.sha256"
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.read_text() == hashlib.sha256(synthetic).hexdigest()
    assert interactive(run, b"gsk_" + secrets.token_hex(27).encode())[0] != 0
    assert target.read_text() == hashlib.sha256(synthetic).hexdigest()
    assert all(synthetic not in f.read_bytes() for f in run.rglob("*") if f.is_file())


@pytest.mark.parametrize("interrupt", [False, True])
def test_bad_key_or_interruption_restores_terminal(run, interrupt):
    assert interactive(run, b"bad-test-value", interrupt=interrupt)[0] != 0
    assert not (run / "worker-key.sha256").exists()


@pytest.mark.parametrize("case", ["redirected", "expired", "changed", "no_grant", "retired", "missing_history", "changed_history"])
def test_no_environment_or_stdin_fallback(run, case):
    secret = "gsk_" + secrets.token_hex(28)
    if case == "retired":
        write(run / "binding-retired.json", {})
    if case in ("missing_history", "changed_history"):
        path = run / "preview/held.json"
        write(path, json.loads(path.read_bytes()) | {"retired_keys_sha256": "a" * 64})
        if case == "changed_history":
            write(run / "retired-keys.json", [])
        from evaluation.groq_worker import identity
        with pytest.raises(FileNotFoundError if case == "missing_history" else ValueError):
            identity(run)
    if case == "changed":
        write(run / "preview/request.json", {"change": True})
    if case == "expired":
        path = run / "preview/held.json"
        write(path, json.loads(path.read_bytes()) | {"experiment_expires_at": "2020-01-01T00:00:00Z"})
    p = subprocess.run(command(run, "--serve" if case == "no_grant" else "--bind"),
                       input=secret.encode(), capture_output=True, timeout=15,
                       env={"PATH": "/usr/bin:/bin", "GROQ_API_KEY": secret})
    assert p.returncode and secret.encode() not in p.stdout + p.stderr
    assert b"(hidden)" not in p.stderr and not (run / "worker-key.sha256").exists()


def test_private_review_requires_zdr_and_zero_cost(run):
    from evaluation.groq_worker import reviewed_terms
    job = json.loads((run / "preview/held.json").read_bytes())
    grant = {"key_sha256": hashlib.sha256(secrets.token_bytes(32)).hexdigest(), "input_upper_bound": 3728}
    finger = run / "worker-key.sha256"
    finger.write_text(grant["key_sha256"])
    finger.chmod(0o600)
    grant["input_bound_proof_sha256"] = write(run / "preview/input-bound.json", {
        "request_sha256": job["request_sha256"], "manifest_sha256": job["manifest_sha256"],
        "job_id": job["job_id"], "local_input_upper_bound": 3728})
    grant["approval_sha256"] = write(run / "approval.json", {})
    grant["project_sha256"] = write(run / "project.json", {
        "key_project_confirmed": True, "model_allowed": True})
    for denied in ("zdr", "free", "fallback", "fee", "conversion", "quota", None):
        grant["privacy_review_sha256"] = write(run / "privacy_review.json", {"inference_zdr": denied != "zdr"})
        grant["free_terms_sha256"] = write(run / "free_terms.json", {
            "free_only": denied != "free", "paid_fallback": denied == "fallback",
            "paid_conversion": denied == "conversion", "quota_verified": denied != "quota",
            "max_charge_microusd": int(denied == "fee")})
        if denied is None:
            reviewed_terms(run, job, grant)
        else:
            with pytest.raises(ValueError):
                reviewed_terms(run, job, grant)
    # Even a matching credential file and reviewed grant cannot revive a retired key.
    job["retired_keys_sha256"] = write(run / "retired-keys.json", [grant["key_sha256"]])
    with pytest.raises(ValueError):
        reviewed_terms(run, job, grant)
    job.pop("retired_keys_sha256")
    (run / "retired-keys.json").unlink()
    write(run / "project.json", {"changed": True})
    with pytest.raises(ValueError):
        reviewed_terms(run, job, grant)


def test_secret_scope_closes_on_error_and_blocks_child_creation(monkeypatch):
    from evaluation import groq_worker as launcher

    monkeypatch.delenv(launcher.KEY, raising=False)
    monkeypatch.setattr(launcher, "prompt", lambda: "gsk_" + secrets.token_hex(28))
    with pytest.raises(InterruptedError):
        with launcher.credential() as fingerprint:
            assert len(fingerprint) == 64 and launcher.KEY in os.environ
            for event in ("os.exec", "subprocess.Popen", "os.fork", "os.posix_spawn"):
                with pytest.raises(PermissionError):
                    launcher.prevent_children(event, ())
            raise InterruptedError()
    assert launcher.KEY not in os.environ

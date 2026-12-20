"""PTY operator checks. Only disposable identities and non-provider credentials."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from pathlib import Path
import secrets
import select
import signal
import subprocess
import sys
import time
from uuid import uuid4

import pytest

from evaluation.groq_confirmation import ConfirmationError, Review


def synthetic_review():
    return Review(str(uuid4()), "a" * 64, "b" * 64, sha256(secrets.token_bytes(36)).hexdigest(),
                  datetime.now(timezone.utc) + timedelta(minutes=8))


def tty_answer(review, case):
    """Exercise a foreground terminal, without ever echoing a response into pytest logs."""
    import pty
    import termios

    api = Path(__file__).resolve().parents[1]
    program = """
import sys, datetime, hashlib, secrets, fcntl, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
sys.path.insert(0,sys.argv[1])
from evaluation.groq_confirmation import Review, confirm, ConfirmationError
job,request,manifest,mode=sys.argv[2:]
seconds={'timeout':125.35, 'expired':-1}.get(mode,480)
deadline=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=seconds)
review=Review(job,request,manifest,hashlib.sha256(secrets.token_bytes(36)).hexdigest(),deadline)
try:
    stamp=confirm(review)
    assert stamp.tzinfo==datetime.timezone.utc
except ConfirmationError as error:
    print('DECISION',str(error),flush=True)
    sys.exit(1)
print('DECISION accepted',flush=True)
"""
    args = [sys.executable, "-I", "-B", "-c", program, str(api), review.job,
            review.request, review.manifest, case]
    terminal, slave = pty.openpty()
    try:
        proc = subprocess.Popen(args, stdin=slave, stdout=slave, stderr=slave,
                                start_new_session=True, env={"PATH": "/usr/bin:/bin"})
    finally:
        os.close(slave)
    deadline = time.monotonic() + 9
    sent, output = False, b""
    try:
        while time.monotonic() < deadline:
            if not select.select([terminal], [], [], .1)[0]:
                continue
            try:
                data = os.read(terminal, 4096)
            except OSError:
                break
            if not data:
                break
            output += data
            if not sent and review.phrase.encode() in output:
                assert not termios.tcgetattr(terminal)[3] & termios.ECHO
                sent = True
                ok = review.phrase.encode()
                if case == "interrupt":
                    proc.send_signal(signal.SIGINT)
                elif case != "timeout":
                    wrong = b"ffffffff" if ok[-8:] != b"ffffffff" else b"00000000"
                    replies = {"exact": ok+b"\n", "return": ok+b"\r", "leading": b" "+ok+b"\n",
                               "trailing": ok+b" \n", "wrong_job": ok[:-8]+wrong+b"\n",
                               "invalid": b"untrusted-test-marker\n", "empty": b"\n",
                               "eof": b"\x04", "partial": ok+b"\x04"}
                    os.write(terminal, replies[case])
        else:
            pytest.fail("Interactive test exceeded its deadline")
        status = proc.wait(timeout=2)
        assert termios.tcgetattr(terminal)[3] & termios.ECHO
        if b"untrusted-test-marker" in output:
            pytest.fail("Terminal input echoed")
        if b"DECISION " not in output:
            pytest.fail("No sanitized terminal decision")
        result = output.split(b"DECISION ")[-1].strip().decode("ascii")
        if result != "accepted":
            assert status == 1
            raise ConfirmationError(result)
        assert status == 0 and sent
    finally:
        os.close(terminal)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)


@pytest.mark.parametrize("case", ["exact", "return"])
def test_immediate_exact_answer(case):
    tty_answer(synthetic_review(), case)


@pytest.mark.parametrize("case,reason", [
    ("invalid", "confirmation_mismatch"),
    ("leading", "confirmation_edge_whitespace"),
    ("trailing", "confirmation_edge_whitespace"),
    ("wrong_job", "confirmation_job_mismatch"),
    ("empty", "confirmation_cancelled"),
    ("eof", "terminal_eof"),
    ("partial", "incomplete_confirmation"),
    ("interrupt", "confirmation_interrupted"),
    ("timeout", "confirmation_timeout"),
    ("expired", "authorization_expired"),
])
def test_reason_without_input(case, reason):
    with pytest.raises(ConfirmationError, match=f"^{reason}$"):
        tty_answer(synthetic_review(), case)


@pytest.mark.parametrize("field,value,code", [
    ("job", str(uuid4()), "job_changed"),
    ("request", "c" * 64, "disclosure_changed"),
    ("manifest", "d" * 64, "disclosure_changed"),
    ("fingerprint", "e" * 64, "credential_binding_changed"),
])
def test_changed_after_review(field, value, code):
    review = synthetic_review()
    with pytest.raises(ConfirmationError, match=code):
        review.revalidate(replace(review, **{field: value}))


def test_utc_deadline_and_margin():
    review = synthetic_review()
    india = timezone(timedelta(hours=5, minutes=30))
    review.revalidate(replace(review, deadline=review.deadline.astimezone(india)))
    assert 0 < review.remaining() <= 355
    with pytest.raises(ConfirmationError, match="invalid_expiry_timezone"):
        replace(review, deadline=review.deadline.replace(tzinfo=None))
    with pytest.raises(ConfirmationError, match="insufficient_release_window"):
        replace(review, deadline=datetime.now(india)+timedelta(seconds=123)).remaining()

"""Foreground operator confirmation for the one-shot Groq fixture launcher.

Only a successful decision and its UTC time leave this module. Never include
terminal bytes, credential fingerprints or arbitrary exception text in diagnostics.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hmac import compare_digest
import os
import re
import select
import signal
import termios
import time
from uuid import UUID


class ConfirmationError(Exception):
    """Only fixed reason codes are suitable for the private stop record."""


def check(ok, code):
    if not ok:
        raise ConfirmationError(code)


@dataclass(frozen=True)
class Review:
    job: str
    request: str
    manifest: str
    fingerprint: str = field(repr=False)
    deadline: datetime

    def __post_init__(self):
        try:
            valid = str(UUID(self.job)) == self.job
        except (ValueError, TypeError, AttributeError):
            valid = False
        check(valid, "invalid_job_id")
        check(all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v)
                  for v in (self.request, self.manifest)), "invalid_disclosure")
        check(isinstance(self.fingerprint, str) and re.fullmatch("[a-f0-9]{64}", self.fingerprint),
              "invalid_key_binding")
        check(isinstance(self.deadline, datetime) and self.deadline.utcoffset() is not None,
              "invalid_expiry_timezone")

    def remaining(self):
        remaining = (self.deadline - datetime.now(timezone.utc)).total_seconds()
        check(remaining > 0, "authorization_expired")
        # Preserve the original margin for release and credential verification.
        check(remaining > 125, "insufficient_release_window")
        return remaining - 125

    def revalidate(self, current):
        self.remaining()
        check(current.job == self.job, "job_changed")
        check(current.request == self.request and current.manifest == self.manifest, "disclosure_changed")
        check(compare_digest(self.fingerprint, current.fingerprint), "credential_binding_changed")
        check(current.deadline == self.deadline, "expiry_changed")

    @property
    def phrase(self):
        return "APPROVE FREE ZDR 5120 " + self.job[:8]


def _read_line(review):
    # ICANON returns a single line. A partial Ctrl-D read is never approval.
    limit = min(480, review.remaining())
    end = time.monotonic() + limit
    print(f"Job {review.job}\nRequest SHA-256 {review.request}\nManifest SHA-256 {review.manifest}")
    print("Type only the following line and press Return. Input is hidden. Empty input cancels.")
    print(review.phrase, flush=True)
    ready = select.select([0], [], [], max(0, end - time.monotonic()))[0]
    check(ready and time.monotonic() < end, "confirmation_timeout")
    review.remaining()
    raw = os.read(0, 300)
    check(raw, "terminal_eof")
    check(len(raw) < 300, "confirmation_too_long")
    check(raw.endswith(b"\n"), "incomplete_confirmation")
    line = raw[:-1]
    check(line, "confirmation_cancelled")
    check(line == line.strip(b" \t"), "confirmation_edge_whitespace")
    if line.startswith(b"APPROVE FREE ZDR 5120 ") and not compare_digest(line, review.phrase.encode("ascii")):
        raise ConfirmationError("confirmation_job_mismatch")
    check(compare_digest(line, review.phrase.encode("ascii")), "confirmation_mismatch")
    review.remaining()
    return datetime.now(timezone.utc)


def confirm(review):
    """Call only after showing the frozen disclosure, cost and privacy conditions."""
    review.remaining()
    check(all(os.isatty(fd) for fd in (0, 1, 2)) and os.tcgetpgrp(0) == os.getpgrp(),
          "foreground_terminal_required")

    def interrupted(*_):
        raise ConfirmationError("confirmation_interrupted")

    previous = {}
    try:
        original = termios.tcgetattr(0)
        hidden = original[:]
        hidden[0] = (hidden[0] | termios.ICRNL) & ~(termios.IGNCR | termios.INLCR)
        hidden[3] = (hidden[3] | termios.ISIG | termios.ICANON) & ~(termios.ECHO | termios.ECHONL)
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGTSTP):
            previous[sig] = signal.signal(sig, interrupted)
        try:
            # Discard stale input BEFORE displaying the phrase. No file I/O or
            # terminal flush may discard a reply once that prompt is visible.
            termios.tcsetattr(0, termios.TCSAFLUSH, hidden)
            check(not termios.tcgetattr(0)[3] & termios.ECHO, "terminal_echo_enabled")
            return _read_line(review)
        finally:
            termios.tcsetattr(0, termios.TCSAFLUSH, original)
    except (KeyboardInterrupt, InterruptedError):
        raise ConfirmationError("confirmation_interrupted") from None
    except (OSError, termios.error, ValueError):
        raise ConfirmationError("terminal_io_error") from None
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def dispatch_approved_report(factory, job_id, publish):
    """Use the regular dispatcher, leaving enrollment sync pending and unchanged."""
    from sqlalchemy import select
    from app.domain.models import (InvestigationExecutorApproval, InvestigationReportJob,
                                   InvestigationReportOutbox, SyncJob)
    from app.modules.auth.session import utc
    from app.workers.dispatcher import dispatch_once

    def unexpected(*args):
        # The dispatcher catches Exception to schedule broker retries. Abort its
        # entire transaction on unexpected work, without scheduling such a retry.
        raise SystemExit("unexpected_dispatch_target")

    delivered = False

    def on_report(which):
        nonlocal delivered
        if which != job_id or delivered:
            unexpected()
        publish(which)
        delivered = True

    with factory() as locks:
        job = locks.get(InvestigationReportJob, job_id)
        check(job and job.status == "queued" and job.attempts == 0, "job_not_ready")
        approval = locks.scalar(select(InvestigationExecutorApproval).where(
            InvestigationExecutorApproval.job_id == job_id))
        check(approval and approval.state == "ready" and approval.consumed_at is None
              and approval.tenant_id == job.tenant_id and approval.snapshot_id == job.snapshot_id
              and approval.provider == "groq" and approval.model == "openai/gpt-oss-120b"
              and approval.fixture_id == "exact_function", "approval_not_ready")
        check(utc(approval.expires_at) > datetime.now(timezone.utc), "authorization_expired")
        pending = locks.scalars(select(InvestigationReportOutbox.job_id).where(
            InvestigationReportOutbox.status == "pending")).all()
        check(pending == [job_id], "unexpected_outbox")
        # The dedicated fixture also has an enrollment sync. Its row stays locked
        # only during this dispatch_once transaction, which uses SKIP LOCKED.
        locks.scalars(select(SyncJob).where(SyncJob.repository_id == job.repository_id,
            SyncJob.tenant_id == job.tenant_id, SyncJob.status == "pending").with_for_update(nowait=True)).all()
        dispatch_once(factory, publish=unexpected, publish_sync=unexpected, publish_index=unexpected,
                      publish_embedding=unexpected, publish_investigation=unexpected, publish_report=on_report,
                      publish_patch=unexpected, publish_pr=unexpected)
        check(delivered, "delivery_unconfirmed")

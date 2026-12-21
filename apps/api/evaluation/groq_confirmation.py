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


_PASTE_BEGIN = b"\x1b[200~"
_PASTE_END = b"\x1b[201~"


def _validate_line(line, expected):
    """Compare the exact ASCII phrase. Classification never alters the decision."""
    if compare_digest(line, expected):
        return
    check(line, "confirmation_cancelled")
    try:
        text = line.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ConfirmationError("confirmation_invalid_encoding") from None
    check(not any(c.isspace() and not c.isascii() for c in text), "confirmation_unicode_whitespace")
    check(not any(c in "\ufeff\u200b\u200c\u200d\u2060" for c in text), "confirmation_invisible_format")
    check(text.isascii(), "confirmation_non_ascii")
    check(line == line.strip(b" \t"), "confirmation_edge_whitespace")
    check(b"\t" not in line and b"  " not in line, "confirmation_spacing")
    check(line[:1] not in (b'"', b"'", b"\x60") and line[-1:] not in (b'"', b"'", b"\x60"),
          "confirmation_copy_format")
    check(line.lower() != expected.lower(), "confirmation_case_mismatch")
    check(not line.startswith(b"APPROVE FREE ZDR 5120 "), "confirmation_job_mismatch")
    raise ConfirmationError("confirmation_mismatch")


def _read_line(review):
    """Render only the public template. Never echo an arbitrary paste, control sequence or key."""
    end = time.monotonic() + min(480, review.remaining())
    expected = review.phrase.encode("ascii")
    print(f"Job {review.job}\nRequest SHA-256 {review.request}\nManifest SHA-256 {review.manifest}")
    print("Type or paste only the displayed phrase. Check the visible line, then press Return.")
    print("A ? marks a mismatch. Backspace edits, Ctrl-U clears, empty Return cancels.")
    print("Never enter the key here.")
    print("\x1b[?2004h" + review.phrase + "\n> ", end="", flush=True)
    line = bytearray()
    paste = None
    escape = b""

    def show(value):
        check(len(line) + len(value) < 300, "confirmation_too_long")
        # Draw only characters taken from the public expected phrase.
        rendered = bytes(expected[i] if i < len(expected) and expected[i] == b else ord("?")
                         for i, b in enumerate(value, start=len(line)))
        line.extend(value)
        print(rendered.decode("ascii"), end="", flush=True)

    while True:
        ready = select.select([0], [], [], max(0, end - time.monotonic()))[0]
        check(ready and time.monotonic() < end, "confirmation_timeout")
        review.remaining()
        data = os.read(0, 512)
        check(data, "terminal_eof")
        for index, byte in enumerate(data):
            if escape or byte == 27:
                escape += bytes([byte])
                marker = _PASTE_BEGIN if paste is None else _PASTE_END
                check(marker.startswith(escape), "confirmation_terminal_sequence")
                if escape == marker:
                    escape = b""
                    if paste is None:
                        paste = bytearray()
                    else:
                        # Accept one copied line terminator as framing. A paste
                        # never submits itself. Require Return outside the frame.
                        value = bytes(paste)
                        if value.endswith(b"\r\n"):
                            value = value[:-2]
                        elif value.endswith((b"\n", b"\r")):
                            value = value[:-1]
                        check(b"\n" not in value and b"\r" not in value, "confirmation_multiline")
                        check(value and not any(c < 32 or c == 127 for c in value if c != 9),
                              "confirmation_paste_format")
                        show(value)
                        paste = None
            elif paste is not None:
                check(len(paste) < 302, "confirmation_too_long")
                paste.append(byte)
            elif byte in (10, 13):
                check(data[index:] in (b"\n", b"\r", b"\r\n"), "confirmation_multiline")
                _validate_line(bytes(line), expected)
                review.remaining()
                check(time.monotonic() < end, "confirmation_timeout")
                return datetime.now(timezone.utc)
            elif byte == 4:
                raise ConfirmationError("incomplete_confirmation" if line else "terminal_eof")
            elif byte in (8, 127, 21):
                erased = len(line) if byte == 21 else min(len(line), 1)
                if erased:
                    del line[-erased:]
                    print("\b \b" * erased, end="", flush=True)
            else:
                check(byte >= 32 or byte == 9, "confirmation_terminal_sequence")
                show(bytes([byte]))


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
        editor = original[:]
        editor[6] = original[6][:]
        editor[0] &= ~(termios.ICRNL | termios.IGNCR | termios.INLCR | termios.ISTRIP | termios.IXON)
        editor[3] = (editor[3] | termios.ISIG) & ~(
            termios.ICANON | termios.IEXTEN | termios.ECHO | termios.ECHONL)
        editor[6][termios.VMIN] = 1
        editor[6][termios.VTIME] = 0
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGTSTP):
            previous[sig] = signal.signal(sig, interrupted)
        try:
            # Discard stale input BEFORE displaying the phrase. No file I/O or
            # terminal flush may discard a reply once that prompt is visible.
            termios.tcsetattr(0, termios.TCSAFLUSH, editor)
            check(not termios.tcgetattr(0)[3] & termios.ECHO, "terminal_echo_enabled")
            try:
                return _read_line(review)
            finally:
                print("\x1b[?2004l", flush=True)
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

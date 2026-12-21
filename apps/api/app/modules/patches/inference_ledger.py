"""Single-host, owner-controlled durable ledger for explicit pilot inference approval.

This authority is not wired to an HTTP route or a production worker. A local owner
must protect the directory and explicitly approve the complete identity. A committed
claim is never recycled, even when a process dies before transmission. SQLite and a
remote HTTP server cannot provide exactly-once execution.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from uuid import UUID, uuid4

from app.core.report_profiles import LIGHTWEIGHT, STANDARD
from app.modules.patches.validation import safe_path

_HEX = re.compile(r"[0-9a-f]{64}\Z")
_SHA1 = re.compile(r"[0-9a-f]{40}\Z")
_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_MODEL = re.compile(r"[a-z0-9][a-z0-9._-]*:[a-z0-9][a-z0-9._-]*\Z")
_TERMINAL = {"SUCCEEDED", "ABSTAINED", "FAILED", "OUTCOME_UNKNOWN"}
_KEYS = {"version", "tenant_id", "target_repository_id", "target_repository_name", "origin_repository_id",
         "origin_repository_name", "issue_id", "issue_number", "issue_body_sha256", "commit_sha", "investigation_id",
         "snapshot_id", "manifest_sha256", "evidence", "sources", "model", "model_sha256", "endpoint",
         "timeout_seconds", "input_bytes", "output_bytes", "request_sha256", "request_bytes", "transport"}
REASONING_VERSION = "pilot-report-operator-reasoning-v3"
BOUND_VERSIONS = {"pilot-report-operator-identity-v2", REASONING_VERSION}
_REPORT_KEYS = _KEYS | {"provider", "operation", "dataset_sha256", "case_id", "scope", "issued_at",
                        "expires_at", "max_requests"}
_BOUND_REPORT_KEYS = _REPORT_KEYS | {"report_job_id", "report_user_id", "session_binding_sha256",
                                    "approval_purpose"}
_REPORT_DATASET = "8c0cf26291fc15c2f3fcba3c84ec2d82e7f9f382150b4fc74176d5a7b6eeb615"
_REPORT_CASES = {
    "exact_function": ("process_sync fails", "The named function is involved."),
    "ambiguous": ("Repository access is unavailable", "Several modules may be involved."),
    "no_evidence": ("No indexed source found", ""),
}
_REPORT_PATHS = {"src/tasks.py", "src/other.py"}
# Hashes cover the exact sanitized excerpts, not the original fixture files.
# The original bytes and both identities are recorded in the fixture manifest.
_REPORT_SOURCES = {
    "src/tasks.py": (146, "c9e558f87c10fe7e606b4f5bf49104b0c0bc481820b9c6fb5eb8acbcc173674b"),
    "src/other.py": (63, "703c7e8af53315e7a128893006ae0d57393a4e9dfd692fdea1355dff86c3e90d"),
}
_REPORT_CASE_PATHS = {
    "exact_function": {"src/tasks.py"},
    "ambiguous": {"src/tasks.py", "src/other.py"},
    "no_evidence": set(),
}


class LedgerError(ValueError):
    """A sanitized failure; never include private request data."""


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False


def _id(value):
    return type(value) is int and 0 < value < 2**63


def _hex(value):
    return isinstance(value, str) and bool(_HEX.fullmatch(value))


def canonical_identity(identity: dict) -> bytes:
    """Validate and canonically serialize the complete approval identity, without source text."""
    if not isinstance(identity, dict):
        raise LedgerError("identity_invalid")
    version = identity.get("version")
    report_scope = version == "pilot-report-inference-identity-v1" or version in BOUND_VERSIONS
    expected_keys = _BOUND_REPORT_KEYS if version in BOUND_VERSIONS else (
        _REPORT_KEYS if report_scope else _KEYS)
    if version == REASONING_VERSION:
        expected_keys = expected_keys | {"supervisor_cdhash", "response_kind"}
        if (not isinstance(identity.get("supervisor_cdhash"), str)
                or not re.fullmatch(r"[0-9a-f]{40}", identity["supervisor_cdhash"])
                or identity.get("response_kind") not in ("ollama", "controlled")):
            raise LedgerError("identity_invalid")
    if set(identity) != expected_keys:
        raise LedgerError("identity_invalid")
    if (identity["version"] not in {"pilot-inference-identity-v1", "pilot-report-inference-identity-v1",
                                     *BOUND_VERSIONS}
            or (report_scope and not _valid_report_scope(identity))
            or (version in BOUND_VERSIONS and not _valid_bound_report(identity))
            or not all(_id(identity[k]) for k in ("tenant_id", "target_repository_id", "origin_repository_id", "issue_id", "issue_number"))
            or not all(isinstance(identity[k], str) and _NAME.fullmatch(identity[k]) for k in ("target_repository_name", "origin_repository_name"))
            or not all(_hex(identity[k]) for k in ("issue_body_sha256", "manifest_sha256", "model_sha256", "request_sha256"))
            or not isinstance(identity["commit_sha"], str) or not _SHA1.fullmatch(identity["commit_sha"])
            or not _uuid(identity["investigation_id"]) or not _uuid(identity["snapshot_id"])
            or not isinstance(identity["model"], str) or not _MODEL.fullmatch(identity["model"])
            or "cloud" in identity["model"].lower() or identity["endpoint"] != "http://127.0.0.1:11434"
            or type(identity["timeout_seconds"]) is not int or not 1 <= identity["timeout_seconds"] <= 30
            or type(identity["input_bytes"]) is not int or not 1 <= identity["input_bytes"] <= (16384 if report_scope else 524288)
            or type(identity["output_bytes"]) is not int or not 1 <= identity["output_bytes"] <= (65536 if report_scope else 307200)
            or type(identity["request_bytes"]) is not int or not 1 <= identity["request_bytes"] <= identity["input_bytes"]
            or not isinstance(identity["transport"], dict)
            or set(identity["transport"]) != {"cloud_disabled", "deny_nonloopback", "follow_redirects", "trust_env"}
            or identity["transport"]["cloud_disabled"] is not True
            or identity["transport"]["deny_nonloopback"] is not True
            or identity["transport"]["follow_redirects"] is not False
            or identity["transport"]["trust_env"] is not False):
        raise LedgerError("identity_invalid")
    sources, evidence = identity["sources"], identity["evidence"]
    min_items = 0 if report_scope else 1
    if (not isinstance(sources, list) or not min_items <= len(sources) <= 5
            or not isinstance(evidence, list) or not min_items <= len(evidence) <= 30
            or report_scope and bool(sources) != bool(evidence)):
        raise LedgerError("identity_invalid")
    paths = set()
    for item in sources:
        if (not isinstance(item, dict) or set(item) != {"path", "byte_length", "sha256"}
                or not isinstance(item["path"], str) or not safe_path(item["path"]) or item["path"] in paths
                or type(item["byte_length"]) is not int or not 0 < item["byte_length"] <= 131072
                or not _hex(item["sha256"])):
            raise LedgerError("identity_invalid")
        paths.add(item["path"])
    if report_scope:
        case_paths = _REPORT_CASE_PATHS.get(identity.get("case_id"))
        if (case_paths is None or paths != case_paths
                or any((item["byte_length"], item["sha256"]) != _REPORT_SOURCES.get(item["path"])
                       for item in sources)):
            raise LedgerError("identity_invalid")
    ids = set()
    for item in evidence:
        if (not isinstance(item, dict) or set(item) != {"id", "path", "start_line", "end_line", "fingerprint"}
                or not _uuid(item["id"]) or item["id"] in ids or item["path"] not in paths
                or type(item["start_line"]) is not int or type(item["end_line"]) is not int
                or not 1 <= item["start_line"] <= item["end_line"] or not _hex(item["fingerprint"])):
            raise LedgerError("identity_invalid")
        ids.add(item["id"])
    if report_scope:
        expected_ranges = {} if identity.get("case_id") == "no_evidence" else {"src/tasks.py": (1, 4)}
        if identity.get("case_id") == "ambiguous":
            expected_ranges["src/other.py"] = (1, 2)
        for item in evidence:
            if (item["path"] not in _REPORT_PATHS
                    or (item["start_line"], item["end_line"]) != expected_ranges.get(item["path"])
                    or item["fingerprint"] != _REPORT_SOURCES[item["path"]][1]):
                raise LedgerError("identity_invalid")
        if {item["path"] for item in evidence} != set(expected_ranges):
            raise LedgerError("identity_invalid")
    try:
        return json.dumps(identity, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeError):
        raise LedgerError("identity_invalid") from None


def _valid_report_scope(identity: dict) -> bool:
    """Local report approvals are limited to the frozen, synthetic three-case packet."""
    try:
        issued = datetime.fromisoformat(identity["issued_at"].replace("Z", "+00:00"))
        expires = datetime.fromisoformat(identity["expires_at"].replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        case = identity["case_id"]
        if (identity["operation"] != "investigation_report" or identity["scope"] != "synthetic_only"
                or identity["dataset_sha256"] != _REPORT_DATASET or case not in _REPORT_CASES
                or type(identity["max_requests"]) is not int or identity["max_requests"] != 1
                or not isinstance(identity["issued_at"], str) or not isinstance(identity["expires_at"], str)
                or issued.tzinfo is None or expires.tzinfo is None or issued > now
                or not timedelta(seconds=1) <= expires - issued <= timedelta(minutes=15)
                or expires <= now or identity["provider"] != "ollama"
                or (identity["model"], identity["model_sha256"]) not in {
                    (STANDARD.model, STANDARD.manifest), (LIGHTWEIGHT.model, LIGHTWEIGHT.manifest)}
                or identity["timeout_seconds"] > 30 or identity["input_bytes"] > 16384
                or identity["output_bytes"] > 65536
                or identity["target_repository_name"] not in {"synthetic/report-fixture", "alice/public"}
                or identity["origin_repository_name"] != identity["target_repository_name"]
                or identity["target_repository_id"] != 902 or identity["origin_repository_id"] != 902
                or identity["issue_id"] != 990 or identity["issue_number"] != 5
                or identity["commit_sha"] != "a" * 40):
            return False
        return True
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _valid_bound_report(identity: dict) -> bool:
    """A distinct identity prevents controlled test consent becoming operator consent."""
    return (_uuid(identity.get("report_job_id")) and _id(identity.get("report_user_id"))
            and _hex(identity.get("session_binding_sha256"))
            and identity.get("approval_purpose") == ("operator-local-reasoning-only"
                 if identity["version"] == REASONING_VERSION else "operator-synthetic-report-only"))


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class PilotLedger:
    """SQLite ledger, authoritative for cooperating processes on a single trusted host."""

    def __init__(self, directory: Path):
        """Open an existing authority; a missing file must never reset spent claims."""
        self.directory = Path(directory)
        if not self.directory.is_absolute():
            raise LedgerError("ledger_directory_invalid")
        try:
            directory_stat = self.directory.lstat()
            if (not stat.S_ISDIR(directory_stat.st_mode) or directory_stat.st_uid != os.getuid()
                    or stat.S_IMODE(directory_stat.st_mode) != 0o700):
                raise LedgerError("ledger_directory_invalid")
            self.path = self.directory / "pilot-approval.sqlite3"
            self._verify_file()
            with closing(self._connect()) as db:
                if db.execute("PRAGMA user_version").fetchone()[0] != 1 or db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise LedgerError("ledger_corrupt")
                db.execute("SELECT identity_hash, request_sha256, request_bytes, identity, state, claim_token FROM approvals LIMIT 0")
                db.execute("SELECT identity_hash, event, timestamp FROM audit LIMIT 0")
        except LedgerError:
            raise
        except (OSError, sqlite3.Error, ValueError):
            raise LedgerError("ledger_unavailable") from None

    @classmethod
    def create(cls, directory: Path):
        """Explicitly initialize a new authority in a newly created private directory.

        Callers must pin the authority externally; creating another authority is not
        equivalent to reopening a lost one and must never recycle previous approval.
        """
        directory = Path(directory)
        if not directory.is_absolute():
            raise LedgerError("ledger_directory_invalid")
        try:
            os.mkdir(directory, 0o700)
            obj = object.__new__(cls)
            obj.directory = directory
            obj.path = directory / "pilot-approval.sqlite3"
            fd = os.open(obj.path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
            obj._verify_file()
            obj._initialize()
            return cls(directory)
        except LedgerError:
            raise
        except (OSError, sqlite3.Error, ValueError):
            raise LedgerError("ledger_unavailable") from None

    def _verify_file(self):
        data = self.path.lstat()
        if (not stat.S_ISREG(data.st_mode) or data.st_uid != os.getuid() or data.st_nlink != 1
                or stat.S_IMODE(data.st_mode) != 0o600):
            raise LedgerError("ledger_file_invalid")

    def _connect(self):
        self._verify_file()
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", isolation_level=None, timeout=10, uri=True)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = FULL")
        # On macOS this requests F_FULLFSYNC for stronger synchronization. It does
        # not prove power-loss durability or protect against rollback by this user.
        db.execute("PRAGMA fullfsync = ON")
        if db.execute("PRAGMA fullfsync").fetchone()[0] != 1:
            db.close()
            raise LedgerError("ledger_durability_unavailable")
        db.execute("PRAGMA trusted_schema = OFF")
        if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
            db.close()
            raise LedgerError("ledger_journal_invalid")
        return db

    def _initialize(self):
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE approvals (identity_hash TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL UNIQUE, "
                       "request_bytes INTEGER NOT NULL, identity BLOB NOT NULL, state TEXT NOT NULL, claim_token TEXT, "
                       "CHECK(state IN ('AWAITING_EXPLICIT_APPROVAL','APPROVED','ATTEMPT_CLAIMED','SUCCEEDED', "
                       "'ABSTAINED','FAILED','OUTCOME_UNKNOWN','INVALIDATED')), "
                       "CHECK((state IN ('AWAITING_EXPLICIT_APPROVAL','APPROVED','INVALIDATED') AND claim_token IS NULL) OR "
                       "(state IN ('ATTEMPT_CLAIMED','SUCCEEDED','ABSTAINED','FAILED','OUTCOME_UNKNOWN') AND claim_token IS NOT NULL)))")
            db.execute("CREATE TABLE audit (id INTEGER PRIMARY KEY, identity_hash TEXT NOT NULL REFERENCES approvals(identity_hash), "
                       "event TEXT NOT NULL, timestamp TEXT NOT NULL)")
            db.execute("PRAGMA user_version = 1")
            db.execute("COMMIT")

    def _transaction(self, operation):
        try:
            db = self._connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                result = operation(db)
                db.execute("COMMIT")  # FULL synchronization before returning a claim.
                return result
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            finally:
                db.close()
        except LedgerError:
            raise
        except (OSError, sqlite3.Error, ValueError):
            raise LedgerError("ledger_unavailable") from None

    @staticmethod
    def _event(db, identity_hash, event):
        db.execute("INSERT INTO audit(identity_hash,event,timestamp) VALUES(?,?,?)", (identity_hash, event, _stamp()))

    def prepare(self, identity: dict) -> str:
        raw = canonical_identity(identity)
        if identity["model"] == LIGHTWEIGHT.model and identity["version"] != REASONING_VERSION:
            raise LedgerError("signed_lightweight_scope_required")
        key = sha256(raw).hexdigest()
        def operation(db):
            existing = db.execute("SELECT identity, state FROM approvals WHERE identity_hash=?", (key,)).fetchone()
            if existing:
                if existing[0] != raw:
                    raise LedgerError("identity_mismatch")
                return key
            db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,NULL)",
                       (key, identity["request_sha256"], identity["request_bytes"], raw, "AWAITING_EXPLICIT_APPROVAL"))
            self._event(db, key, "PREPARED")
            self._event(db, key, "AWAITING_EXPLICIT_APPROVAL")
            return key
        return self._transaction(operation)

    def approve(self, identity_hash: str, *, request_sha256: str, request_bytes: int, confirmation: str) -> None:
        """Explicit local action only; callers must establish human authorization externally.

        This method is intentionally not exposed through application routes or workers.
        The string is a guard against accidental use, not proof of human identity.
        """
        if (not _hex(identity_hash) or not _hex(request_sha256) or type(request_bytes) is not int
                or confirmation != f"APPROVE {identity_hash} {request_sha256}"):
            raise LedgerError("approval_invalid")
        def operation(db):
            row = db.execute("SELECT request_sha256,request_bytes,state FROM approvals WHERE identity_hash=?", (identity_hash,)).fetchone()
            if row != (request_sha256, request_bytes, "AWAITING_EXPLICIT_APPROVAL"):
                raise LedgerError("approval_invalid")
            db.execute("UPDATE approvals SET state='APPROVED' WHERE identity_hash=?", (identity_hash,))
            self._event(db, identity_hash, "APPROVED")
        self._transaction(operation)

    def claim(self, identity: dict, *, request_sha256: str, request_bytes: int) -> str:
        raw = canonical_identity(identity)
        key = sha256(raw).hexdigest()
        if (request_sha256 != identity["request_sha256"] or type(request_bytes) is not int
                or request_bytes != identity["request_bytes"]):
            raise LedgerError("approval_invalid")
        def operation(db):
            row = db.execute("SELECT identity,request_sha256,request_bytes,state FROM approvals WHERE identity_hash=?", (key,)).fetchone()
            if row != (raw, request_sha256, request_bytes, "APPROVED"):
                raise LedgerError("claim_unavailable")
            if identity["version"] == REASONING_VERSION:
                # BEGIN IMMEDIATE serializes all workers using this experiment ledger.
                # A lost response spends the case just as a successful response does.
                spent = db.execute("SELECT 1 FROM approvals WHERE claim_token IS NOT NULL "
                                   "AND json_extract(CAST(identity AS TEXT),'$.version')=? "
                                   "AND json_extract(CAST(identity AS TEXT),'$.case_id')=? "
                                   "AND json_extract(CAST(identity AS TEXT),'$.response_kind')=? LIMIT 1",
                                   (REASONING_VERSION, identity["case_id"], identity["response_kind"])).fetchone()
                if spent:
                    raise LedgerError("reasoning_case_already_claimed")
            token = str(uuid4())
            result = db.execute("UPDATE approvals SET state='ATTEMPT_CLAIMED',claim_token=? WHERE identity_hash=? AND state='APPROVED'", (token, key))
            if result.rowcount != 1:
                raise LedgerError("claim_unavailable")
            self._event(db, key, "ATTEMPT_CLAIMED")
            return token
        return self._transaction(operation)

    def begin_guest_handoff(self, identity: dict, token: str) -> None:
        raw = canonical_identity(identity)
        key = sha256(raw).hexdigest()
        if identity["version"] != REASONING_VERSION or not _uuid(token):
            raise LedgerError("guest_claim_unavailable")
        def operation(db):
            row = db.execute("SELECT identity,claim_token,state FROM approvals WHERE identity_hash=?", (key,)).fetchone()
            previous = db.execute("SELECT 1 FROM audit WHERE identity_hash=? AND event='GUEST_HANDOFF_STARTED'", (key,)).fetchone()
            if row != (raw, token, "ATTEMPT_CLAIMED") or previous:
                raise LedgerError("guest_claim_unavailable")
            self._event(db, key, "GUEST_HANDOFF_STARTED")
        self._transaction(operation)

    def finish(self, identity_hash: str, claim_token: str, outcome: str) -> None:
        if not _hex(identity_hash) or not _uuid(claim_token) or outcome not in _TERMINAL:
            raise LedgerError("outcome_invalid")
        def operation(db):
            result = db.execute("UPDATE approvals SET state=? WHERE identity_hash=? AND state='ATTEMPT_CLAIMED' AND claim_token=?", (outcome, identity_hash, claim_token))
            if result.rowcount != 1:
                raise LedgerError("outcome_invalid")
            self._event(db, identity_hash, outcome)
        self._transaction(operation)

    def mark_outcome_unknown(self, identity_hash: str) -> None:
        """An explicit recovery decision; never return the entitlement to APPROVED."""
        if not _hex(identity_hash):
            raise LedgerError("identity_invalid")
        def operation(db):
            result = db.execute("UPDATE approvals SET state='OUTCOME_UNKNOWN' WHERE identity_hash=? AND state='ATTEMPT_CLAIMED'", (identity_hash,))
            if result.rowcount != 1:
                raise LedgerError("outcome_invalid")
            self._event(db, identity_hash, "OUTCOME_UNKNOWN")
        self._transaction(operation)

    def invalidate(self, identity_hash: str) -> None:
        """Invalidate only an unclaimed package; a consumed claim stays consumed."""
        if not _hex(identity_hash):
            raise LedgerError("identity_invalid")
        def operation(db):
            result = db.execute("UPDATE approvals SET state='INVALIDATED' WHERE identity_hash=? AND state IN ('AWAITING_EXPLICIT_APPROVAL','APPROVED')", (identity_hash,))
            if result.rowcount != 1:
                raise LedgerError("invalidation_invalid")
            self._event(db, identity_hash, "INVALIDATED")
        self._transaction(operation)

    def status(self, identity_hash: str) -> str:
        if not _hex(identity_hash):
            raise LedgerError("identity_invalid")
        def operation(db):
            row = db.execute("SELECT state FROM approvals WHERE identity_hash=?", (identity_hash,)).fetchone()
            if not row:
                raise LedgerError("identity_unknown")
            return row[0]
        return self._transaction(operation)

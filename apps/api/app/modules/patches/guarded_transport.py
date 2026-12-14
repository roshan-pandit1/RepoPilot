"""Single-use exact-byte transport for a separately revalidated local pilot.

Not registered as a production provider. This cannot authenticate an Ollama process,
prove host egress policy, or reconstruct the database. Existing scoped-job guards must
remain until the application independently verifies and integrates those boundaries.
"""
from __future__ import annotations

import asyncio
from hashlib import sha256
from hmac import compare_digest
import json
from typing import Callable

import httpx

from app.core.report_profiles import LIGHTWEIGHT
from app.modules.patches.inference_ledger import BOUND_VERSIONS, REASONING_VERSION, LedgerError, canonical_identity


def _no_duplicates(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _json(raw):
    try:
        result = json.loads(raw, object_pairs_hook=_no_duplicates)
        if not isinstance(result, dict):
            raise ValueError("not an object")
        return result
    except (ValueError, UnicodeError, RecursionError, TypeError):
        raise LedgerError("invalid_transport_payload") from None


class _BytesStream(httpx.AsyncByteStream):
    def __init__(self, content: bytes):
        self._content = content

    async def __aiter__(self):
        yield self._content


class GuardedPilotTransport(httpx.AsyncBaseTransport):
    """Claim a durable entitlement immediately before forwarding exact chat bytes.

    The inner transport, resolver and ledger are trusted application-owned dependencies,
    not values accepted from an HTTP request or a model. A claim is never released after
    an exception, cancellation or ambiguous network outcome.
    """

    def __init__(self, *, ledger, identity: dict, frozen_request: bytes,
                 resolve_current_identity: Callable[[], dict], inner: httpx.AsyncBaseTransport):
        if not isinstance(frozen_request, bytes) or not frozen_request or not callable(resolve_current_identity):
            raise LedgerError("invalid_transport_configuration")
        if not isinstance(inner, httpx.AsyncBaseTransport):
            raise LedgerError("invalid_transport_configuration")
        self._ledger = ledger
        self._identity = identity
        self._identity_bytes = canonical_identity(identity)
        if identity["model"] == LIGHTWEIGHT.model and identity["version"] != REASONING_VERSION:
            raise LedgerError("signed_lightweight_scope_required")
        self._identity_sha256 = sha256(self._identity_bytes).hexdigest()
        self._frozen = frozen_request
        self._digest = sha256(frozen_request).hexdigest()
        self._resolve = resolve_current_identity
        self._inner = inner
        self._claim_token: str | None = None
        self._preflight: set[str] = set()
        # Metadata revalidation and claim must not race on one transport.
        self._request_lock = asyncio.Lock()
        self.validate_frozen_request(identity, frozen_request)
        if identity.get("version") == REASONING_VERSION and type(inner) is httpx.MockTransport:
            raise LedgerError("real_report_transport_not_enabled")
        if identity.get("version") in BOUND_VERSIONS and type(inner) is not httpx.MockTransport:
            from app.modules.investigation.guest_report_transport import GuestReportTransport
            if type(inner) is not GuestReportTransport or inner.identity_digest != self._identity_sha256:
                raise LedgerError("real_report_transport_not_enabled")

    @staticmethod
    def validate_frozen_request(identity: dict, frozen_request: bytes) -> None:
        """Check the same request envelope and scope at preparation and execution."""
        payload = _json(frozen_request)
        options = payload.get("options")
        if (identity.get("endpoint") != "http://127.0.0.1:11434"
                or identity.get("request_sha256") != sha256(frozen_request).hexdigest()
                or type(identity.get("request_bytes")) is not int
                or identity["request_bytes"] != len(frozen_request)
                or payload.get("model") != identity["model"] or payload.get("stream") is not False
                or payload.get("truncate") is not False or payload.get("shift") is not False
                or not isinstance(payload.get("messages"), list) or not isinstance(payload.get("format"), dict)
                or not isinstance(options, dict) or type(options.get("num_ctx")) is not int
                or not 1 <= options["num_ctx"] <= 8192 or type(options.get("num_predict")) is not int
                or not 1 <= options["num_predict"] <= 2048):
            raise LedgerError("invalid_transport_configuration")
        if identity.get("version") in {"pilot-report-inference-identity-v1", *BOUND_VERSIONS}:
            GuardedPilotTransport._validate_report_request(payload, identity)

    @property
    def approved_identity(self) -> dict:
        """Return the non-secret scope bound into this transport as a defensive copy."""
        return json.loads(self._identity_bytes)

    @staticmethod
    def _validate_report_request(payload: dict, identity: dict) -> None:
        """Bind report scope metadata to the exact prompt before approval is prepared."""
        try:
            # Import lazily: the provider imports this transport, but the module is
            # fully loaded by the time a report transport is constructed.
            from app.modules.investigation.ollama_report_provider import SYSTEM_INSTRUCTION

            messages = payload["messages"]
            if (set(payload) != {"model", "messages", "format", "stream", "truncate", "shift", "keep_alive", "options"}
                    or payload["format"] != {"type": "object"} or payload["keep_alive"] != 0
                    or len(messages) != 2 or messages[0] != {"role": "system", "content": SYSTEM_INSTRUCTION}
                    or not isinstance(messages[1], dict) or set(messages[1]) != {"role", "content"}
                    or messages[1].get("role") != "user" or not isinstance(messages[1].get("content"), str)):
                raise ValueError
            data = _json(messages[1]["content"].encode("utf-8"))
            expected_keys = {"investigation_id", "repository_id", "issue_id", "issue_number", "title", "body",
                "labels", "comments", "snapshot_id", "commit_sha", "evidence", "truncated", "repository_name",
                "content_is_untrusted", "issue_state", "issue_created_at", "issue_updated_at", "issue_retrieved_at",
                "omitted_evidence_ids", "input_token_estimate", "input_token_budget", "output_token_reserve"}
            if (set(data) != expected_keys or data["content_is_untrusted"] is not True
                    or data["issue_state"] != "unknown" or data["issue_created_at"] is not None
                    or data["issue_updated_at"] is not None or data["issue_retrieved_at"] is not None
                    or type(data["truncated"]) is not bool
                    or type(data["input_token_estimate"]) is not int
                    or not 0 <= data["input_token_estimate"] <= 4096
                    or data["input_token_budget"] != 4096 or data["output_token_reserve"] != 1024):
                raise ValueError
            expected = {
                "investigation_id": identity["investigation_id"],
                "repository_id": str(identity["target_repository_id"]),
                "repository_name": identity["target_repository_name"],
                "issue_id": str(identity["issue_id"]), "issue_number": identity["issue_number"],
                "snapshot_id": identity["snapshot_id"], "commit_sha": identity["commit_sha"],
            }
            if any(data.get(key) != value for key, value in expected.items()):
                raise ValueError
            title, body = {"exact_function": ("process_sync fails", "The named function is involved."),
                           "ambiguous": ("Repository access is unavailable", "Several modules may be involved."),
                           "no_evidence": ("No indexed source found", "")}[identity["case_id"]]
            if (data.get("title") != title or data.get("body") != body
                    or sha256(body.encode("utf-8")).hexdigest() != identity["issue_body_sha256"]
                    or data.get("labels") != [] or data.get("comments") != []
                    or data.get("omitted_evidence_ids") != []):
                raise ValueError
            evidence = data.get("evidence")
            if not isinstance(evidence, list) or len(evidence) != len(identity["evidence"]):
                raise ValueError
            allowed_sources = {item["path"]: item for item in identity["sources"]}
            for item in evidence:
                if (not isinstance(item, dict)
                        or set(item) != {"chunk_id", "snapshot_id", "commit_sha", "path", "symbol",
                                         "start_line", "end_line", "citation", "excerpt", "excerpt_truncated"}
                        or item.get("excerpt_truncated") is not False):
                    raise ValueError
                source = allowed_sources.get(item.get("path"))
                excerpt = item.get("excerpt")
                path = item.get("path")
                symbol = {"src/tasks.py": "process_sync", "src/other.py": "other"}.get(path)
                citation = (f'https://github.com/{identity["target_repository_name"]}/blob/'
                            f'{identity["commit_sha"]}/{path}#L{item.get("start_line")}-L{item.get("end_line")}')
                if (source is None or not isinstance(excerpt, str)
                        or item.get("symbol") != symbol or item.get("citation") != citation
                        or item.get("snapshot_id") != identity["snapshot_id"]
                        or item.get("commit_sha") != identity["commit_sha"]
                        or len(excerpt.encode("utf-8")) != source["byte_length"]
                        or sha256(excerpt.encode("utf-8")).hexdigest() != source["sha256"]):
                    raise ValueError
            normalized = [{"id": item["chunk_id"], "path": item["path"],
                           "start_line": item["start_line"], "end_line": item["end_line"]}
                          for item in evidence]
            approved = [{key: item[key] for key in ("id", "path", "start_line", "end_line")}
                        for item in identity["evidence"]]
            if normalized != approved:
                raise ValueError
            options = payload["options"]
            if (set(options) != {"num_ctx", "num_predict", "temperature", "seed"}
                    or options.get("num_ctx") != 8192 or options.get("num_predict") != 1024
                    or options.get("temperature") != 0 or options.get("seed") != 0
                    or payload.get("truncate") is not False or payload.get("shift") is not False):
                raise ValueError
        except (KeyError, TypeError, ValueError, IndexError):
            raise LedgerError("invalid_report_approval_scope") from None

    async def _metadata(self, request: httpx.Request) -> httpx.Response:
        # A failed or interrupted recheck must not retain earlier evidence.
        self._preflight.discard(request.url.path)
        if request.url.path == "/api/show" and _json(request.content) != {"model": self._identity["model"]}:
            raise LedgerError("invalid_transport_payload")
        response = await self._inner.handle_async_request(request)
        raw = bytearray()
        try:
            if response.is_stream_consumed:
                if len(response.content) > 65536:
                    raise LedgerError("invalid_transport_metadata")
                raw.extend(response.content)
            else:
                async for chunk in response.aiter_raw():
                    if len(chunk) > 65536 - len(raw):
                        raise LedgerError("invalid_transport_metadata")
                    raw.extend(chunk)
        finally:
            await response.aclose()
        data = _json(bytes(raw))
        if response.status_code != 200 or response.headers.get("content-encoding", "identity").lower() != "identity":
            raise LedgerError("invalid_transport_metadata")
        path = request.url.path
        if path == "/api/status":
            valid = isinstance(data.get("cloud"), dict) and data["cloud"].get("disabled") is True
        elif path == "/api/tags":
            models = data.get("models")
            matches = [row for row in models if isinstance(row, dict) and row.get("name") == self._identity["model"]] if isinstance(models, list) and len(models) <= 1024 else []
            valid = (len(matches) == 1 and matches[0].get("digest") == self._identity["model_sha256"]
                     and type(matches[0].get("size")) is int and matches[0]["size"] > 0
                     and isinstance(matches[0].get("details"), dict) and matches[0]["details"].get("format") == "gguf"
                     and not matches[0].get("remote_host") and not matches[0].get("remote_model"))
        else:
            valid = (isinstance(data.get("details"), dict) and data["details"].get("format") == "gguf"
                     and isinstance(data.get("capabilities"), list) and "completion" in data["capabilities"]
                     and not data.get("remote_host") and not data.get("remote_model"))
        if not valid:
            raise LedgerError("invalid_transport_metadata")
        self._preflight.add(path)
        return httpx.Response(response.status_code, headers=response.headers, stream=_BytesStream(bytes(raw)), request=request)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        async with self._request_lock:
            return await self._handle_async_request(request)

    async def _handle_async_request(self, request: httpx.Request) -> httpx.Response:
        target = request.url
        if (target.scheme != "http" or target.host != "127.0.0.1" or target.port != 11434
                or target.username or target.password or target.query or target.fragment
                or request.headers.get("host") != "127.0.0.1:11434"
                or any(name in request.headers for name in ("authorization", "proxy-authorization", "cookie"))):
            raise LedgerError("invalid_transport_endpoint")
        allowed = {("GET", "/api/status"), ("GET", "/api/tags"),
                   ("POST", "/api/show"), ("POST", "/api/chat")}
        if (request.method, target.path) not in allowed:
            raise LedgerError("invalid_transport_endpoint")
        if target.path != "/api/chat":
            return await self._metadata(request)
        if self._claim_token is not None:
            raise LedgerError("attempt_already_claimed")
        body = request.content
        if (self._preflight != {"/api/status", "/api/tags", "/api/show"}
                or not isinstance(body, bytes) or len(body) != len(self._frozen)
                or not compare_digest(body, self._frozen)
                or not compare_digest(sha256(body).hexdigest(), self._digest)
                or canonical_identity(self._identity) != self._identity_bytes
                or canonical_identity(self._resolve()) != self._identity_bytes):
            raise LedgerError("approved_identity_mismatch")
        # claim() must commit with FULL synchronous durability before it returns.
        token = self._ledger.claim(self._identity, request_sha256=self._digest, request_bytes=len(body))
        self._claim_token = token
        try:
            if self._identity["version"] == REASONING_VERSION:
                self._inner.authorize_claim(self._ledger, self._identity, token)
            return await self._inner.handle_async_request(request)
        except (Exception, asyncio.CancelledError):
            try:
                self._ledger.finish(self._identity_sha256, token, "OUTCOME_UNKNOWN")
            except Exception:
                # The committed claim remains spent even if terminal recording fails.
                pass
            raise

    def finish(self, outcome: str) -> None:
        """Record a result only after the trusted caller has validated the response."""
        if self._claim_token is None:
            raise LedgerError("attempt_not_claimed")
        self._ledger.finish(self._identity_sha256, self._claim_token, outcome)

    async def aclose(self) -> None:
        await self._inner.aclose()

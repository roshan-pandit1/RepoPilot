# Phase 4A.3 — Local report preparation

**Status: PARTIAL. No model inference was performed.** The restored Ollama
application has been verified statically, and synthetic operator-approval
primitives have been tested. Actual local report dispatch remains disabled.
The production provider remains mock-default, retrieval remains `terms-v2`,
and the production evidence-v2 writer remains disabled.

## Runtime and retained model

The user authorized restoring the retained Ollama 0.40.16 artifact without a
download. A copy was made at
`/Users/roshan/repopilot-phase4a3-ollama-kx44cLjr/Ollama.app` from the
previously verified read-only DMG. Its parent directory is owner-only. The
copy passed `codesign --verify --deep --strict`; `spctl --assess --type
execute` reported `accepted`, source `Notarized Developer ID`. The signing
team is `3MU9H2V9Y9` (Infra Technologies, Inc.). Its bundle version is
0.40.16 and CLI binary SHA-256 is
`5c3cf935be8d896433a5caefefc8857bc2bb9e32c77c35e7c3d38b7c5919822f`.
The app occupies approximately 693 MiB. The read-only DMG mount was detached.
The previous app and Qwen model store were preserved.

The retained registry manifest SHA-256 is
`dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364`.
All five referenced config/layer blobs were rehashed and matched their
declared digests and sizes. The Qwen model blob is 4,683,074,048 bytes and
hashes to `60e05f2100071479f596b964f89f510f057ce397ea22f2833a0cfe029bfc2463`.
The active local manifest hashes to
`4aaba1ee422af93aad53ecbdfc8a159770cf254a9950b7a4304cf9ee3555ef31`; it
preserves the registry config and layers and adds the registry manifest as a
layer. This static check does **not** establish what an Ollama daemon will
return from `/api/tags`. No daemon was started in this phase, and neither
runtime API identity nor actual model loading was tested.

## Approval preparation

The new versioned synthetic operator identity binds an existing exact request
to a tenant, user, report job, and domain-separated session digest. It keeps
the frozen source, model, operation, expiry, byte limits and one-use ledger
checks. It is a distinct identity from the controlled-response approval, so
that approval cannot be reclassified into operator consent. Preparation
records `AWAITING_EXPLICIT_APPROVAL`; it does not grant permission.

`require_current_report_job` is a **read-only diagnostic**, not an actual
execution authorization. It revalidates local job, owner, session, membership,
repository/installation guards, evidence and ledger state. It does not lock
rows, recheck GitHub access, or prevent state changes after it returns. The
operator identity is limited to an exact `httpx.MockTransport` by the guarded
transport. There is no authenticated API or Celery selection for real local
inference. In particular, a normal queued mock job must not be treated as a
held operator-approved job: it may be dispatched before operator approval.
No controlled test confirmation authorizes real inference.

Before real execution, implement a durable held-job/approval handoff, an
authenticated and CSRF-protected selection path, a separately recorded
operator approval bound to the exact final request and current session/job,
and lock/lease and remote-authorization rechecks before sending and before
publication. The worker must never downgrade to mock if these checks fail.
The present diagnostic helper is not sufficient for those steps.

## Isolation and resource canary

`evaluation/phase4a3_isolation_probe.py` runs fixed application-owned Python
code only. On this host the canary exited successfully, served its assigned
loopback listener, and observed `EPERM` when connecting to another loopback
port, binding another port, and forking a child. A single RSS sample was
15,024 KiB. The process ran with a small clean environment and an 8-second
watchdog; the sampled-RSS threshold causes failure and cleanup of the owned
process group. The sample is not a process-tree peak or a hard memory ceiling.

This was **not an Ollama daemon test**. The policy denies child forks, while
the model runtime may require a separate runner process. It has not been
shown to support model loading. The loopback listener has no client
authentication, and the canary does not establish filesystem confinement or
that an Ollama daemon cannot receive another local client's request. No
metadata-only daemon was launched. A separate verified process/daemon identity,
model-tag identity, egress restriction and process-tree resource monitoring
contract remain prerequisites for real inference.

## Verification

- Focused local authorization, isolation, P19.2 ledger/transport, report
  provider and controlled-report tests: **122 passed, 0 failed, 0 skipped**,
  with one existing pytest configuration warning.
- Affected PostgreSQL selection before the final canary-only changes:
  **122 passed, 0 failed, 0 skipped**, one warning, on fresh marked disposable
  databases. The PostgreSQL server was stopped; logs and JUnit XML are at
  `/Users/roshan/repopilot-phase4a3-pg-W0vErQMK/`.
- Ruff for the full API tree and `git diff --check` passed. The macOS fixed
  canary was executed separately; its results above are observed behavior,
  not a claim about the restored model runtime.
- No model inference, real repository-source processing, paid call, model
  download, production deployment or remote Git mutation was performed.

## Three-call request once the remaining gates pass

The proposed authorization remains exactly three local Qwen2.5-Coder 7B
Q4_K_M calls: one each for the existing `exact_function`, `ambiguous`, and
`no_evidence` developer-authored synthetic cases; no retries; estimated input
budget 4,096 units; output cap 1,024 tokens; context 8,192 tokens; timeout
30 seconds per call; 64 KiB response ceiling. Actual model token use, memory,
latency and diagnostic quality are unmeasured. The input estimate is not an
exact tokenizer count. Exact final request bytes, IDs and hashes must be
frozen and reviewed before requesting that separate inference approval.

**Inference readiness: BLOCKED. MVP release: NO_GO.**

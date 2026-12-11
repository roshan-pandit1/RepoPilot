# Phase 4A.4: held controlled-report qualification

**Status: PARTIAL. No model inference was performed.** This phase adds a
held state and separately bound approval to the existing **test-only**
controlled report workflow. It does not authorize a real Ollama request.
The production report provider, retrieval default and evidence-v2 writer
remain unchanged.

The authenticated, CSRF-protected controlled request creates a report job
in `held` state without an outbox entry. Its distinct operator identity binds
the tenant, user, session, job and exact request to the local ledger. A
separately recorded approval and current authorization and evidence checks
are required before release adds an outbox entry. The worker continues to
use the guarded `httpx.MockTransport`; an operator identity is explicitly
rejected for real transport. Migration 0027 adds the held state. The
controlled workflow is gated to test settings.

The isolated PostgreSQL, Redis, dispatcher, Celery, API, Next.js and WebKit
test used synthetic GitHub and controlled responses. It observed a held job
with zero attempts and no outbox, rejection before approval, then one
processed outbox and one persisted controlled report after the test ledger
was approved. WebKit rendered held status, the completed report and history
after refresh. The browser test submitted the approval actions through the
authenticated proxy using test JavaScript; the application does not yet
provide interactive prepare/release controls. Evidence is retained in the
owner's isolated qualification artifacts, outside this repository.
An additional disposable WebKit fixture verified an expired approval is
displayed as expired, the release is rejected, and no outbox is created.
The read-only report endpoint distinguishes pending, expired and unavailable
approval records without claiming to revalidate the ledger.

The final full backend suite passed 1,872 tests, with 56 skips and two
warnings, using a fresh marked disposable PostgreSQL cluster. Skips reflect
opt-in service, platform or local-provider prerequisites; no skipped test is
claimed as passed. The focused PostgreSQL selection passed 83 tests, including fresh and
0026-to-0027 migration, Alembic drift, concurrent prepare/release,
revocation before worker claim and historical-readability coverage. The
frontend suite passed 130 tests on Node 24.18.0; TypeScript, ESLint and the
production build passed. Ruff and `git diff --check` passed. These results
include controlled test responses and do not qualify real inference.

The restored Ollama 0.40.16 application passed code-signature and notarization
checks. A restricted metadata-only daemon reported `qwen2.5-coder:7b` with
manifest digest `dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364`,
matching the retained manifest. The daemon exited cleanly. One sampled RSS
value was 28,240 KiB; it is not a peak process-tree measurement or a hard
memory limit. The sandbox denied child processes and model-weight reads, so
this is not a demonstrated usable inference environment. No inference ran.

## Remaining gates

- The controlled approval cannot authorize real transport. A separately
  reviewed authenticated operator handoff, remote authorization and
  worker/lease checks before sending and publication are still required.
- There is no application control to prepare and release an operator request.
  The test's separately recorded ledger approval is not a real inference grant.
- An expired held request cannot be renewed or replaced under the existing
  one-report-per-investigation and ledger replay constraints. Do not bypass
  those constraints. A recovery contract and UI are needed.
- Ledger invalidation before a worker claims an attempt prevents its
  controlled call. A claimed attempt cannot be recalled by ledger
  invalidation; publication checks are a separate boundary.
- A model-capable isolation policy, process-tree monitoring and exact frozen
  request identities remain unqualified. A metadata-only daemon is not proof
  that inference can run safely.

Do not request or execute the proposed three synthetic model calls until these
prerequisites pass. Diagnostic citation validity is not proof of a correct
model diagnosis. MVP release remains NO_GO.

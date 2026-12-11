# Phase 4A.5: local report integration

**Status: PARTIAL. No model inference was performed.** The interactive
workflow described here is restricted to controlled synthetic responses.
It is not an approval path for real Ollama transport.

The test-gated UI can prepare a held request, show its request digest and
approval key, and release it after an operator separately records approval.
Release itself is not approval. The API still checks the authenticated user,
CSRF, repository access, exact request and the job-bound ledger identity.
The controlled transport cannot reach the model daemon.

On disposable PostgreSQL, Redis, dispatcher and Celery services, WebKit
clicked the preparation and release controls. The unapproved release was
rejected, a separately recorded test-ledger approval allowed release, and a
controlled report was displayed and reopened after refresh. A separate
browser run cancelled an expired request and verified the original job and
approval remained with zero outbox entries and reports. The browser runs
used the immediately preceding frontend build; the final source adds only a
safe error-message mapping, which has separate frontend test coverage.
The displayed `pending` state indicates an unexpired approval record, not a
live ledger assertion that an operator has approved it.
Another controlled browser fixture verified that invalid provider output
is displayed as a failure, persists after reopening, and produces no report.

The final full backend suite passed 1,884 tests with 56 skips and two
warnings against a fresh disposable PostgreSQL cluster. The skips require
separate service, platform or model prerequisites. A prior focused PostgreSQL
selection passed 84 tests, and the final full suite includes the added
publication-revocation cases. Frontend tests passed 133 tests; TypeScript,
ESLint and the production build passed on Node 24.18.0. Ruff and
`git diff --check` passed. These results overlap and must not be added.

An expired held request may be explicitly cancelled. This retains the old
job and approval record and does not create an outbox, retry or re-arm the
old digest. A deliberate new investigation produces a distinct request and
requires separate approval. Cancellation is limited to the test-only
controlled mode and is idempotent. No migration was needed.

The controlled worker now reconstructs the evidence-bound request immediately
before its ledger claim. A regression reproduces source or manifest changes
during provider metadata preflight and verifies the controlled chat endpoint
is not reached. This check is not a proof that authorization cannot change
after the claim or that an in-flight request can be recalled.

An additional synthetic regression reproduced publication revocation during
provider processing for evidence-v1. The worker now applies the existing
version-aware snapshot-readability contract before its controlled transport
claim and again under the publication transaction's snapshot/publication
locks. A revoked publication cannot be sent after the preflight recheck or
persisted after a response. Revocation after bytes have already been sent
cannot recall those bytes.

The retained model manifest and all six referenced blobs were rehashed and
matched their recorded sizes and digests. The 4,683,074,048-byte model blob
hash was `60e05f2100071479f596b964f89f510f057ce397ea22f2833a0cfe029bfc2463`.
A metadata-only Ollama 0.40.16 daemon ran with an empty model store and no
access to retained weights. Separate canaries observed denied file and network
access, inherited per-process limits and owned process-group cleanup. A
sampled process-tree RSS peak of 94,976 KiB is neither a hard memory limit
nor a measurement of model loading. No model was loaded.

## Outstanding execution gates

- Operator-bound real transport remains explicitly blocked by the existing
  guard. The controlled `MockTransport` result is not genuine model output.
- A model-capable daemon boundary must establish peer authentication or
  equivalent exclusive access, egress isolation, runner and descendant
  supervision, and appropriate resource limits. The metadata canaries do
  not establish these properties for an actual model run.
- The real worker handoff must bind the verified daemon and model, exact
  frozen request and one-use approval, with current access and evidence
  checks before sending and publication. Controlled tests do not qualify it.
- Actual model memory, latency, output quality and the proposed 30-second
  timeout can only be measured during separately approved inference.

Do not infer approval for the proposed three calls from this phase. Production
retrieval and report defaults remain unchanged; MVP release is NO_GO.

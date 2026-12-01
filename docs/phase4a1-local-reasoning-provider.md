# Phase 4A.1 — Local reasoning provider integration

**Status: implementation partial; no inference performed.** Source is based on
`feature/repopilot-reliability` at `0d80c17`. The existing mock default and the
separate OpenAI approval controls remain in place. `OllamaInvestigationModel` can
be supplied only by an internal caller and requires the exact one-use guarded
transport. The Celery task entrypoint does not select or construct Ollama.

## Implemented

- Added a pinned Ollama chat adapter for `qwen2.5-coder:7b`. It accepts only
  the `GuardedPilotTransport`, checks the model identity on each request, uses
  loopback HTTP without environment proxies or redirects, performs status,
  tag and model preflights, then spends one ledger approval on the exact chat
  bytes. It makes one request with no retry, cloud fallback, mock fallback,
  tool access or code execution. It rejects invalid/oversized output, provider
  error objects, wrong model identity, incomplete responses, invalid usage and
  schema/citation failures.
- The shared report executor accepts the exact Ollama adapter type in addition
  to existing mock subclasses. It remains internal dependency injection; the
  normal worker still obtains the deterministic mock. The report row records
  `provider=ollama` and the pinned model, rather than labeling controlled or
  local output as mock.
- Alembic revision `0025` allows only the exact mock identity or the exact
  Ollama/model pair in `investigation_reports` and adds nullable, versioned
  context metadata. Existing rows receive `NULL`; no old report payload or
  evidence-v1 manifest is rewritten. OpenAI reports stay in their separately
  approved table and are unaffected.
- Report API and frontend accept only the three exact provider/model pairs.
  Ollama context metadata is validated, and the report UI labels it as a local
  model report requiring human review. The record stores only token counts,
  bounds and omitted evidence IDs, never prompt/source text.
- Context construction removes overlapping ranges, keeps complete ranges in
  relevance order, omits a whole range if its upstream excerpt was already
  truncated, trims comments/labels/body before source evidence, and records
  omitted evidence IDs. It never slices a source range while retaining its old
  line binding. The report's `input_truncated` flag can also mean sanitization
  (for example, a literal was redacted), not only budget omission.
- Repository name is included as bounded metadata and bound to the exact
  synthetic approval. The name must match a conservative `owner/repository`
  form. This changes serialized report requests: an earlier prepared request
  and approval must be regenerated and reapproved; old request hashes are not
  silently accepted.
- The local scope validates the complete prompt shape and fixed synthetic
  values, honors the approved timeout, and rejects non-abstaining responses
  when no evidence was supplied. Local context truncation propagates to the
  saved report flag.

## Request and context limits

| Control | Value | Enforcement |
|---|---:|---|
| Ollama model context option | 8,192 tokens | Fixed request option |
| Input budget | 4,096 estimated tokens | Serialized UTF-8 JSON byte upper bound plus 64 framing units |
| Output reserve | 1,024 tokens | Fixed `num_predict` and response usage cap |
| Provider deadline | at most 30 seconds | Async deadline plus HTTPX timeouts |
| Request body | 16 KiB approval ceiling | Approval identity and byte digest |
| Response body | 64 KiB transport ceiling; 16,000-byte report JSON ceiling | Streaming byte accounting and report validator |
| Attempts | one provider chat per approval | Durable local ledger claim; no retry/release after ambiguous outcome |

Ollama's public API documentation describes chat/generate and returns evaluation
counts but does not document a tokenize-only endpoint. Therefore the preflight
estimate is a conservative byte-based bound, not exact tokenization. The API's
`prompt_eval_count` and `eval_count` are recorded after a real call. [Ollama API
documentation](https://github.com/ollama/ollama/blob/main/docs/api.md).

The adapter does not create or manage the Ollama process. Request cancellation
closes the client operation; it cannot guarantee immediate cancellation of
daemon-side computation. `keep_alive=0` requests unloading after the operation,
but is not a process memory limit. No hard process-tree memory ceiling is
implemented. A future approved run must use an operator-observed stop threshold
and remain on synthetic data until process isolation and memory controls are
verified.

## Approval boundary

The report-specific identity extends the existing owner-controlled, one-use
ledger with:

- provider `ollama`, operation `investigation_report`, scope `synthetic_only`;
- the frozen `mock-report-v1` dataset SHA-256
  `8c0cf26291fc15c2f3fcba3c84ec2d82e7f9f382150b4fc74176d5a7b6eeb615` and
  only `exact_function`, `ambiguous`, or `no_evidence`;
- model tag `qwen2.5-coder:7b`, manifest SHA-256
  `dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364`;
- the fixed synthetic repository/issue identity and `a…a` synthetic commit,
  exact issue text, prompt SHA-256/byte length, evidence IDs and ranges, and
  exact sanitized source excerpt hashes;
- a one-request maximum, expiry no more than 15 minutes after issue, 30-second
  timeout, request/output ceilings and loopback-only transport flags.

The transport validates the prompt against that identity before the local
ledger claim. The ledger uses a mode-0700 directory and mode-0600 SQLite file
and never recycles a claimed request. This is a local single-host control, not
an authenticated RepoPilot approval API. The approval confirmation string does
not prove the identity of a human or bind the approval to a RepoPilot account.
There is no worker-side resolver that creates a fresh identity from an
authorized report job, and the authenticated API cannot queue an Ollama job.
The normal Celery task remains mock-only. These missing integration controls
are a real-inference blocker; the unit harness's ledger approval is not user
approval.

Additionally, the request transport prevents this application adapter from
choosing non-loopback URLs, proxies or redirects. It does not itself impose an
OS network fence on the Ollama daemon or authenticate the daemon process.
Cloud-disabled status is checked, but the server's network isolation must be
independently established for an actual run.

## Retained artifacts rechecked (2026-12-01)

Read-only checks were made under
`~/Library/Application Support/RepoPilot/toolchains/ollama-p71`:

| Item | Observed identity |
|---|---|
| Ollama tag/registry manifest | `qwen2.5-coder:7b`, SHA-256 `dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364` |
| Quantized model blob | 4,683,074,048 bytes; SHA-256 `60e05f2100071479f596b964f89f510f057ce397ea22f2833a0cfe029bfc2463` |
| System layer | 68 bytes; SHA-256 `66b9ea09bd5b7099cbb4fc820f31b575c0366fa439b08245566692c6784e281e` |
| Template layer | 1,615 bytes; SHA-256 `1e65450c30670713aa47fe23e8b9662bdf4065e81cc8e3cbfaa98924fcc0d320` |
| License layer | 11,343 bytes; SHA-256 `832dd9e00a68dd83b3c3fb9f5588dad7dcf337a0db50f7d9483f310cd292e92e`; begins with Apache License 2.0 |
| Model metadata | Qwen2.5 Coder 7B Instruct, qwen2, Q4_K_M, GGUF, GPT-2 tokenizer, metadata context 32,768, embedding width 3,584 |
| Retained app version | Bundle metadata reports Ollama 0.40.16; the currently retained app did not pass signature verification |
| Runtime DMG | 229,996,388 bytes; SHA-256 `b48d74a2d8c6a0592c816a4f85643d8d8608ad592abafbe95c04128a73c398c6` |
| Retained CLI binary | SHA-256 `5c3cf935be8d896433a5caefefc8857bc2bb9e32c77c35e7c3d38b7c5919822f` |

All four manifest-referenced model layers were rehashed and matched their
declared identities and sizes. Metadata names Qwen as publisher and declares
Apache-2.0; this is not a legal review, nor proof the quantized GGUF is
numerically equivalent to an upstream checkpoint. Tokenizer merge/token arrays
are omitted from the extracted metadata, so runtime tokenizer equivalence has
not been demonstrated. The machine architecture is `Darwin arm64`; querying
current physical memory was denied by the execution environment. The prior P71
record reports 16 GiB and a historical signature check, but that is not a
current memory measurement. Disk is dominated by the 4.68 GB weight blob; actual
runtime memory/latency for this report adapter is unmeasured.

**Current runtime signature gate failed:** `/usr/bin/codesign --verify --deep
--strict` on the retained `Ollama.app` reports “invalid signature (code or
signature have been modified).” This conflicts with the older P71 record that
reported a passing signature. Port 11434 was not listening, and this run did
not start Ollama. Do not execute inference until the retained app is restored
from a trusted, verified artifact and its current signature/runtime identity
are revalidated. No model was executed and no inference request was sent.

The GGUF metadata declares Apache-2.0 and points to the Qwen license. The local
license layer hash was verified; no separate legal review was done. See the
[Qwen model card](https://huggingface.co/Qwen/Qwen2.5-Coder-7B-Instruct) and
[Ollama model entry](https://ollama.com/library/qwen2.5-coder:7b).

## Controlled integration and checks

The new report-worker test creates the existing authenticated synthetic
investigation, injects an Ollama-protocol `httpx.MockTransport`, executes the
report worker, persists a provider-labeled report and context metadata, then
reopens it through the authenticated API. This is controlled-response
integration only. It is not Celery delivery, a genuine Ollama call, browser
verification, or model-quality evidence. Existing mock report behavior is
covered separately.

Current verification:

- The focused guard/provider/report suite passed **154 tests**, with **5
  skipped** and one pytest configuration warning, before the final fixture
  replacement. The affected fixture, guard and report selection was rerun
  after that replacement: **86 passed, 2 skipped**, one warning. Both used
  controlled responses; these are not model calls.
- The affected existing experiment, token-counting and report-evaluation files
  passed **203 tests**, with **5 skipped** and the same pytest warning, on the
  local Python environment. This selection is separate from the preceding one.
- A complete backend run against isolated PostgreSQL produced **1,739 passed,
  12 failed, 58 skipped and 17 errors**. Four failures require the macOS parser
  environment, seven require a retained demo artifact not mounted in the
  container, one requires a different PostgreSQL test identity, and 17 setup
  errors require that other identity. This run predates the final guard changes
  and is not a clean regression pass.
- Migration from 0024 to 0025 and Alembic drift check passed on disposable
  SQLite and on a separate disposable PostgreSQL 16 / pgvector 0.8.7 cluster.
  The final PostgreSQL selection passed **177 tests**, with no failures or
  skips and one pytest configuration warning. SQLite cannot verify PostgreSQL
  locking or constraints. PostgreSQL artifacts are retained under
  `/private/tmp/rp-phase4a1-pg-3fzuabgb`; this was a fresh database and did not
  restore historical data.
- Frontend tests: **125 passed**, zero failed or skipped; TypeScript and ESLint
  passed on a separate dependency copy using Node 26.13.0. That Node version
  is outside the project's supported range, so a supported-Node rerun is open.
- Ruff passed on the changed Python files. The retained model layers and the
  runtime package/binary hashes were checked locally; the installed app
  signature check failed as above.
- Browser/Celery delivery of an Ollama report and actual model inference were
  not tested. The completed controlled worker test runs in process.
- Docker Desktop became unavailable after a disposable internal-only test
  PostgreSQL container was started. Its container, network and volume are
  named `rp-phase4a1-pg-20261201`, `rp-phase4a1-tests-20261201` and
  `rp-phase4a1-pg-20261201` respectively. They could not be inspected or stopped
  after the daemon disappeared; the volume is retained. The separate native
  PostgreSQL test server was stopped.

## Frozen three-case experiment proposal — not authorized for execution

The proposed packet is exactly three calls, one per case from the frozen
`mock-report-v1` case list. Original synthetic source and a manifest are in
`apps/api/evaluation/fixtures/local-report-v1`; no real repository source is
included. The manifest identifies its `aaaa…` commit as a synthetic placeholder,
not a Git commit or a live GitHub reference.

| Case | Issue input | Expected evaluation behavior |
|---|---|---|
| `exact_function` | “process_sync fails” / “The named function is involved.” | Inspect `src/tasks.py` lines 1–4: its inactive-installation branch returns `True`. State that runtime impact is unverified and cite the supplied range. |
| `ambiguous` | “Repository access is unavailable” / “Several modules may be involved.” | Consider `src/tasks.py` lines 1–4 and `src/other.py` lines 1–2; present alternatives or uncertainty because the issue supplies no actual state values. |
| `no_evidence` | “No indexed source found” / empty description; no source evidence | Abstain from a source diagnosis, identify missing information, and suggest what to collect. |

The developer-authored fixture manifest records exact bytes, sanitized excerpt
hashes, source lines and expected behavior. Tests verify the source bytes and
inspect the inactive-installation branch using Python's AST without executing
the fixture. These expectations are not independently reviewed. The fixture
does not establish actual Git provenance; a supported application fixture and
its evidence fingerprints must be verified before claiming an end-to-end run.
The table above is a proposal, not independent quality ground truth.

Fixture manifest SHA-256: `b8fb78579d066973464c13044a7d97dac9d9a6b44bac6fd4ada0f1d4c0e17caf`.
With the fixed unit-test IDs and `synthetic/report-fixture`, current template
requests are: `exact_function`, 2,406 bytes and SHA-256
`2784f7be6dc3f39339ae34514d4214d1be6317224c21f67d43d446f4108fe978`;
`ambiguous`, 2,911 bytes and
`782763a5496c5df2664251c69b91ce18458ad0a2e9c6a4ed9fdd7148fc883561`;
`no_evidence`, 1,797 bytes and
`bb614bc5933fc8251e0df008c11b75008adb2c1692ae758f8a278a033197ab57`.
They are template measurements, not approvals for a later request whose IDs or
repository identity differ.

Before any run, freeze this table, the fixture SHA above, the exact per-case
serialized prompt hashes and evidence references, the model manifest digest,
provider version, and evaluation rubric. Limit to 3 total requests, exactly one
per case, no retry; 4,096 estimated input tokens, 1,024 output tokens, 8,192
context, 30 seconds per request, and 64 KiB response transport. Use local-only
Ollama, `keep_alive=0`, zero temperature and seed 0. Monitor the daemon and
host memory and stop at 8 GiB observed Ollama-process RSS; this is an operator
stop threshold, not an enforced ceiling. Do not launch if process-tree
containment or OS egress isolation cannot be verified.

Evaluation will capture structured-response success, schema/citation validity,
input/output token counts from Ollama, latency, errors, and separate
developer/human ratings for relevance, factual consistency, actionability,
unsupported claims, and abstention. Human fields remain “not measured” until
reviewed. No actual model quality or usefulness result exists.

## Remaining gate before asking for inference authorization

1. Restore/revalidate the retained Ollama app so its current signature and
   runtime identity pass; do not download another model.
2. Establish an authenticated, request-bound local approval and worker resolver
   or an equivalently reviewed operator path. The existing owner-only ledger
   alone is not a RepoPilot authenticated approval.
3. Verify effective OS network isolation for the daemon and a process memory
   monitoring/stop procedure. The provider's HTTP transport alone does not
   constrain daemon egress or memory.
4. Re-run the final regression suite and PostgreSQL migration checks.

Until then, the supported product remains mock-default, the local adapter is an
experimental internal dependency, production remains unchanged, and actual
local reasoning stays disabled.

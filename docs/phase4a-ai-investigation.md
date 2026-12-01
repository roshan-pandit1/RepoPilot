# Phase 4A: evidence-grounded investigation groundwork

**Status: provider-independent improvements implemented; real language-model
investigation and diagnostic quality remain unverified.** The default retrieval
is still `terms-v2`; the experimental evidence-v2 production writer remains
disabled. No model was downloaded or run in this phase, and no source was sent
to an inference provider.

## Existing architecture and remaining boundaries

`report_worker.py` uses the existing authenticated, tenant-scoped report job,
outbox and lease path. It verifies repository authorization and source identity
before constructing context and rechecks before publication. `reporting.py`
loads verified evidence and reconstructs citation URLs from authoritative data.
The report model accepts a bounded, sanitized `InvestigationInput` and
structured `Draft`: summary, hypotheses, supporting and contradictory evidence,
missing information, next steps and warnings. Hypotheses are marked
`speculative` or `unsupported` and uncertainty is high. Alternative hypotheses
can be expressed as additional hypotheses; remediation can be expressed in
next steps. There is no dedicated structured abstention flag or remediation
field, and references alone cannot establish factual entailment.

The normal unbudgeted model selector is mock-only. The OpenAI adapter and
usage ledger exist behind separate experimental authorization and budget
controls; its actual path is restricted to an approval-bound executor. The
retained Ollama adapter belongs to the patch workflow and is not an
investigation-report provider. The P19.2 durable Ollama approval prototype
does not yet provide a fixed authority, authenticated approval entry point,
worker integration, authenticated daemon or verified egress boundary. Do not
consume the prior approval packet or treat this phase as authorization for a
real provider. In particular, the previously approved MiniLM embedding run is
not reasoning-model approval.

Context projection uses byte limits, sanitized issue/source text and up to
eight verified evidence chunks. It marks truncation with a boolean, but does
not separately record every omitted range or deduplicate overlapping ranges.
The existing model-specific provider path has its own input-token and output
limits; the generic projection's byte bound is not a guaranteed token count.
Its paid adapter also rejects canonical requests larger than 8,192 bytes even
when the broader projection is valid. A regex-based secret screen is not a
complete confidentiality guarantee. Runtime interruption and retry guarantees
are provider-specific; the in-process mock's elapsed-time check is not a hard
preemptive timeout.

## Changes in this phase

- A malformed-source sanitization fallback previously ignored the remaining
  text budget; once the budget became negative, Python's negative slicing
  admitted more content. The fix bounds fallback output and clamps exhausted
  budgets. Regression cases reproduced a 12,000-byte projection against the
  10,000-byte limit before the correction.
- A result containing an error code is rejected even if its JSON is otherwise
  valid. Narrow checks also reject several explicit claims of unperformed
  execution or verification. Neither rule is a general factual-consistency
  detector. Saved reports are revalidated on read, so historical reports
  containing a newly rejected explicit claim may now fail closed. Negated
  uncertainty and ordinary recommendations have regression coverage, but the
  language heuristic can still misclassify phrasing.
- `app/evaluation/investigation_quality.py` aggregates caller-supplied
  source-free observations by provider and model, and judgments separately by
  declared origin and review status. It reports structured-output and citation
  denominators, latency, measured usage and costs, reviewer ratings,
  unsupported-claim and abstention judgments. Unknown values remain unknown;
  no empty result becomes a perfect score or zero cost. Reviewer independence
  is self-declared metadata, not verified by this module. Ratings are per
  judgment, not automatically adjudicated case-level accuracy. The evaluator
  neither calls a model nor proves its observations were produced by one.

## Reasoning-model proposal — not approved or executed

The retained `qwen2.5-coder:7b` Q4_K_M artifact is a candidate for an initial
**synthetic-only** local experiment using the retained Ollama 0.40.16 toolchain.
The existing local registry manifest identifies a 4,683,074,048-byte model
blob with SHA-256
`60e05f2100071479f596b964f89f510f057ce397ea22f2833a0cfe029bfc2463`.
Its metadata and owner-only file presence were inspected, but the blob was not
rehash-verified or executed in this phase. The [Qwen model card](https://huggingface.co/Qwen/Qwen2.5-Coder-7B-Instruct)
and [Ollama model page](https://ollama.com/library/qwen2.5-coder:7b) declare
Apache-2.0. That is not legal clearance or proof that the retained quantized
export equals a specific upstream revision. Disk size is known; runtime memory,
latency, instruction adherence, structured-output reliability and diagnostic
quality are unmeasured.

Before a synthetic-only trial, establish and review a supported investigation
provider path with a fixed model identity, authenticated scoped approval,
bounded request and response, network and resource controls, and no fallback
to paid or external inference. Reverify artifact hashes and toolchain identity;
use only three original synthetic cases: `exact_function`, `ambiguous`, and
`no_evidence` from `apps/api/evaluation/mock-report-v1.json` (SHA-256
`8c0cf26291fc15c2f3fcba3c84ec2d82e7f9f382150b4fc74176d5a7b6eeb615`), with
the synthetic `package()` source in `tests/test_report_model.py` and the
second synthetic range constructed by `tests/test_report_evaluation.py` for
the ambiguous case. Proposed maximum: one request per case, no retries, no
more than 4,096 input tokens or 1,024 output tokens per request, 60 seconds
per request, and a monitored 8 GiB process RSS stop threshold. These are
proposed limits, not measurements or a hard process-tree memory guarantee.
Use a network-isolated, disposable local runtime, no tool execution and no
real repository source. Request the user's separate approval for that exact
packet and any required runtime action after the guard exists. No model
download, credentials or paid inference is proposed. A later real-source trial
needs its own exact source-bound approval and the incomplete guard requirements
must be fulfilled first. Approval does not excuse bypassing them.

## Evaluation and release limitations

The evaluation rubric separates deterministic checks from human judgments of
factual consistency, hypothesis relevance, usefulness, actionability, missing
information, unsupported claims and abstention. It carries denominators,
latency, token and measured-cost fields. Reviewer judgments can be submitted or
adjudicated and identified as developer, self-declared independent human or
model-assisted. Caller-supplied provenance and the identities of independent
reviewers still require external verification. Unknown values remain unscored.
No independent reviewer or actual reasoning-model quality measurement was
created here.

For a future approved evaluation, prepare source-free observation dictionaries
with `run_id`, `case_id`, `provider`, `model`, `outcome` and optional
`structured_valid`, `citation_total`, `citation_valid`, `latency_ms`, token
counts and measured `cost_microusd`. Separately prepare judgments containing
the matching `run_id`, an opaque `reviewer_ref`, declared `origin` and `status`;
use 0–2 ratings for the five quality dimensions and nullable booleans for
unsupported claims and abstention. Invoke `summarize(observations, judgments)`
from `app.evaluation.investigation_quality` in the locked application
environment. Keep raw reports and identifiable reviewer materials in separate
restricted storage; use only sanitized opaque identifiers in this input.
Preserve original disagreements and adjudication records outside the aggregate.
Do not treat an empty or developer-labeled run as independent validation.

The existing synthetic app and browser workflow exercises the mock report path;
it is not evidence of real reasoning. Real-model execution, an end-to-end
local provider, calibrated usefulness, independent human review, private-source
controls and production operations remain release gates. The MVP verdict is
**NO_GO**.

## Verification in this phase

On code commit `84b7e717394d2c32915af8bbc6dc1af5b1c7db2f`, the full backend
suite ran against an isolated disposable PostgreSQL environment: **1,756
passed, 58 skipped, zero failed or errors**. The skipped selections require
explicitly opted-in worker, macOS sandbox, disposable PostgreSQL, parser-broker,
local-runtime, model-capture or trusted-host configurations. A focused host
selection passed **127** with **5 skips**. A separate real-PostgreSQL report,
authorization, evidence, historical-readability and idempotency selection
passed **211** with no skips; its network profile denied outbound connections
except the disposable database port. These selections overlap the full suite.
Ruff and `git diff --check` passed. The prior Phase 3D model-capture opt-in was
not activated. No provider inference was performed in these tests.

An isolated synthetic full-stack retry at the same application commit passed
three WebKit stages: connection/indexing, investigation/mock report, and keyed
retry/deliberate reinvestigation. It exercised PostgreSQL, Redis, dispatcher,
Celery, API and frontend; the second tenant received 404 for investigation,
evidence, report and CIE. The retry persisted one index and publication,
three investigations with manifests and processed outboxes, and one mock
report with processed outbox. Source-fingerprint, evidence-manifest and
report-citation checks passed. Browser logs contained zero JavaScript errors,
one aborted dashboard fetch, an expected disabled-PR 503 and an initial report
404. The OAuth navigation used a synthetic callback rather than live GitHub.

The **first attempt failed** after refresh with `timeout repo option`; its logs
did not establish the cause. The retry changed the browser harness to wait for
the repository toggle to become enabled before clicking. That timing change is
plausible but is not proof of the original failure's cause. The wait correction
is retained in the repository; both attempts and the private patch are retained
in the Phase 4A full-stack artifact directory. One original verifier JSON had a
stale database label despite checking the correct isolated target; a separate
corrected evidence file preserves that distinction. Owned services were stopped;
their disposable volumes and evidence were retained. This is mock-provider
browser evidence, not real AI or live GitHub acceptance.

## Phase 4A.1 implementation update

The local provider implementation, 0025 report compatibility change, exact
synthetic-scope guard, and controlled-response worker test are documented in
[`phase4a1-local-reasoning-provider.md`](phase4a1-local-reasoning-provider.md).
No model inference was performed. The retained `Ollama.app` signature check
failed on revalidation, and the existing local ledger is not an authenticated
RepoPilot approval route; therefore the three-case experiment remains disabled.

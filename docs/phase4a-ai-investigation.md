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
use only a small list of original synthetic issue/evidence examples with an
explicit request count and time/resource budget. Request the user's separate
approval for that exact packet and any required runtime action. No model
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

# Phase 3A: retrieval benchmark

**Status: provisional development baseline; independent quality qualification is PARTIAL.**
No independent relevance labels or independent validation/test cases were available locally.
The production `terms-v2` ranking has not been changed. No external requests or model calls
were required for this phase.

## Current retrieval

`build_queries_for_version` constructs up to three bounded keyword queries from the issue
title and body. PostgreSQL English full-text search ranks source and paths, with an exact
symbol boost. The `terms-v2` merge protects the original leading results and applies a
bounded issue-token/symbol rerank to the remaining candidates. Retrieval is fenced by the
tenant, repository, snapshot and pinned commit, limits per-query and total evidence, and
constructs commit-pinned citations. Python source is chunked using the existing source
selection and AST chunker; symbol and Tree-sitter metadata are useful but do not establish
semantic relationships or relevance. CIE analyzes retrieved evidence separately.

The old 19-case issue-report fixture has 23 developer-authored positive ranges in 16 cases,
with three cases lacking scoreable relevance labels. The old experiments helped select
`terms-v2`; these cases are **in-sample**, not independent test data. Git verification
confirms the labeled ranges and symbols exist; it does not establish the presence of a real
defect, complete relevance, or independent adjudication. The historical local Git revision
is not documented as a pre-fix revision of real issues.

## Frozen dataset and review

The versioned [development manifest](../apps/api/evaluation/fixtures/phase3a-development-v1.json)
retains the original issue text and binary labels, adds label provenance and review status,
and identifies the original local Git commit `30705da4c044192cab4ac207e253ab8e8a1bd100`.
The manifest SHA-256 is `848b40ccc78e8321f081690956f0249651d78a7ca1300d0c62560a1b1d9f4a00`.
The [split manifest](../apps/api/evaluation/fixtures/phase3a-splits-v1.json), SHA-256
`ede4bc63a9fc958f4f49f1ede5fe7f8d338129692a6bcae36a3cccd3eda5b71c`, assigns all 19
cases to development. Validation and holdout are intentionally **empty**, not fabricated.
No case has an adjudicated expected abstention. The manifest validator detects changed
contents, identities, labels, split leakage and review-queue contamination.

The [blinded review queue](../apps/api/evaluation/fixtures/phase3a-review-queue-v1.json)
omits predictions and inherited labels. The [labeling protocol](phase3a-label-review.md)
describes independent review, disagreements, pre-fix source checks for real cases, and
ground-truth freezing. It is a queue for adjudication, not evidence that review occurred.
Coverage gaps include documented real defects, real pre-fix issue contexts, configuration,
database and dependency problems as independently judged categories. Related cases share a
repository and cannot support claims about cross-repository generalization.

## Current PostgreSQL capture

A fresh local PostgreSQL cluster was seeded by the existing fixture and source ingestion
code from local Git objects. Its capture process was subject to a macOS outbound network
rule permitting only that PostgreSQL port. No repository code was executed. The snapshot
contained 104 files and 889 chunks. The current retrieval implementation at commit
`33ba2f1a37deee3c7e4db3e9e8277171c347e6b2` was invoked directly using the production
`terms-v2` query builder and reranker: three queries maximum, ten candidates per query,
twenty evidence items and a three-second SQL statement timeout. This is not an API/worker
or load test. The raw output is metadata only; it contains no source bodies or credentials.
The [ranked capture](../apps/api/evaluation/fixtures/phase3a-terms-v2-capture-v1.json) and
[scored report](../apps/api/evaluation/fixtures/phase3a-terms-v2-report-v1.json) are retained
for reproduction; the report records their content hashes and per-case results.

The 19-case development run returned 298 candidates; all 298 citations and source slices
were checked locally against the pinned Git objects and matching stored fingerprints.
This is not a live GitHub navigation check. In the top ten there were 170 returned chunks,
of which 15 matched a known positive range and 155 were unjudged. The 23 labels are not
complete ground truth. Three cases have no known positive range and are excluded from
recall, MRR, nDCG and file/symbol hit metrics. No abstention outcome was adjudicated.

| Metric | Observed development result |
| --- | ---: |
| Macro known-label Recall@1 / @3 / @5 / @10 | 0.375 / 0.500 / 0.5625 / 0.71875 |
| MRR / known-label nDCG@10 | 0.5177 / 0.5469 |
| File hit@10 / symbol hit@10 | 13/16 / 13/16 |
| P@5 lower–upper bounds, macro over all 19 cases | 0.126–0.895 |
| Explicit abstention outcomes evaluated | 0 |
| Direct retrieval median / nearest-rank p95 | 76.553 / 134.380 ms |

The committed runner was repeated at `847a7b03d2c2ddd652b4ecd38b3e2225f28bc6fb` in a
second new local PostgreSQL cluster. Its five capture and guard tests passed. Known-label
recall, MRR, nDCG, precision bounds and the 298/298 local citation checks matched; its
median/p95 direct retrieval times were 76.378/114.024 ms. This is a repeat on the same
development cases, not an independent sample. The repeat's private artifacts are retained
outside the checkout; its differing timings are not averaged with the recorded baseline.

The known-label nDCG and recall measure only inherited positives; unjudged results are
not declared irrelevant. The large P@5 bounds reflect missing judgments, not measured
false positives. A seeded case-bootstrap interval may be generated by the scorer but is
exploratory: related cases and a single repository violate its independence assumptions.
Neither the small in-sample score nor its interval supports a commercial accuracy claim.

Observed misses are leads for investigation, not established root causes. In
`repository_access`, neither inherited range appeared in the top 20; early results included
the Alembic environment and test fixtures. `python_chunking` first matched its labeled
function at rank 17, and `citation_boundaries` missed both inherited ranges in the top 20.
`embedding_cache` retrieved one known range at rank 4 and another at rank 15. The
`insufficient_details` case returned ten candidates, but no human established whether the
system should abstain. Vocabulary mismatch, source chunk boundaries, ranking and cross-file
relationships are hypotheses to test on development data. Test and migration files may
also compete with application source; unlabeled hits cannot be called irrelevant without
review. Symbol extraction and missing dependency/context relationships need separately
adjudicated examples before a causal claim.

## Reproduction and metrics

On macOS with the project's locked Python dependencies, local Git objects and PostgreSQL
tools plus pgvector already installed, run from the checkout:

```sh
python3 apps/api/evaluation/fixtures/phase3a_validate_manifest.py
python3 apps/api/evaluation/run_phase3a_local.py \
  --artifact-parent /path/to/private-existing-directory \
  --postgres-bin /path/to/postgresql/bin
```

Use the project interpreter for both commands. The runner refuses changed retrieval files,
creates a uniquely named private cluster and a marked empty database, runs the capture under
the macOS network policy, writes ranked metadata and scored JSON, stops its own PostgreSQL,
and retains the private artifacts. The artifact parent must use a simple path without shell
metacharacters or spaces. It never accepts an existing application database. The
OS policy is a network restriction, not a general filesystem or process sandbox. On other
platforms, use an independently verified equivalent network boundary and the guarded
capture test; the supplied runner fails closed. The existing database fixture drops its
tables during teardown, hence the empty-database guard is mandatory.

The scorer reports macro recall over cases with positive labels, reciprocal rank of the
first known positive, and graded nDCG using unique known positive ranges. Precision is
reported as judged-only and as fixed-five lower/upper bounds: returned unjudged positions
may be nonrelevant or relevant, and unfilled positions cannot be relevant. File/symbol
hit@10 asks whether any verified item shares a labeled file/symbol; evidence coverage is
macro known-positive range recall@10. Citation counts and abstention denominators are
explicit. P50 is the median of per-case direct retrieval timings; p95 is nearest rank.
The report independently checks manifest integrity, query identities, source paths/ranges,
URLs and current implementation hashes. The raw capture is not cryptographically signed;
its database fingerprint and execution assertions rely on the controlled capture run.

## Phase 3B candidate and promotion gate

First collect independently adjudicated, repository-disjoint validation and sealed holdout
cases; freeze issue contexts, pre-fix source revisions and labels before seeing outputs.
Use the development misses to test a narrow candidate: preserve PostgreSQL lexical retrieval,
add deterministic symbol-aware candidates and bounded graph-based context expansion, then
evaluate reciprocal-rank fusion. Semantic pgvector retrieval and lightweight reranking are
later candidates only after a permitted, reproducible local representation is available;
no embeddings are downloaded or models activated in Phase 3A.

Before implementation promotion, require at least 30 independently adjudicated holdout
issues across at least five unrelated repositories, with two independent reviewers and
documented disagreement resolution. Freeze splits by repository/issue family and record
pre-fix revisions, versions and scope. On identical snapshots and budgets, require a paired
improvement of at least 0.05 in macro known-label Recall@10, a nonnegative MRR change,
and a positive lower 95% repository-cluster bootstrap bound for the recall difference;
otherwise gather more data or keep the baseline. Require zero source/citation integrity
or tenant-scope regressions, no more than a 25% p95 direct-retrieval latency increase,
and no material per-category regression after adjudication. Record corpus size, hardware,
cost and uncertainty. These are proposed engineering gates, not validated customer targets.
`terms-v2` remains the default until those gates are met.

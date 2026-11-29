# Phase 3B: experimental retrieval ablation

**Experimental implementation verified on development fixtures; independent quality
qualification BLOCKED.** The production investigation path still defaults to `terms-v2`.
No model was downloaded or activated and no external request was made. The 19 Phase 3A
cases remain exclusively in development: their 23 positive ranges were developer-authored,
incomplete and previously used during retrieval work. There are no independent labels,
validation cases or holdout cases. Unjudged chunks are not negative judgments.

## Evidence and frozen baseline

The paired capture used implementation commit `a4918672ece46c838e0b92d1e6979efab42c05db`,
the unchanged Phase 3A manifest SHA-256
`848b40ccc78e8321f081690956f0249651d78a7ca1300d0c62560a1b1d9f4a00`, split SHA-256
`ede4bc63a9fc958f4f49f1ede5fe7f8d338129692a6bcae36a3cccd3eda5b71c`, and local source
commit `30705da4c044192cab4ac207e253ab8e8a1bd100` / tree
`beac4e3116133a810f679761e17a7441fa77c2d7`. The same newly constructed snapshot was used
for every variant: 104 files, 889 chunks, PostgreSQL 16.16, pgvector 0.8.7, 128 MB
shared buffers and 4 MB work memory. Relevance labels were not supplied to the retrieval
functions; scoring was performed after candidate capture.

The [compressed raw paired output](../apps/api/evaluation/fixtures/phase3b-paired-development-v1.json.gz)
contains all four ranked lists, per-case scores, timings, candidate counts and source
implementation hashes. Its compressed SHA-256 is
`f6ce46514bffccb4b7d313b3179df2a445643be5c6b8b36fcdf55fad03f0b17a`; the uncompressed
JSON SHA-256 is `d6af475acd32326ec218596c85f0c3cc9bcdf729846a9cd74f341175fe74742a`.
It contains metadata and GitHub-shaped citations, not source bodies or credentials.
Locally verify and inspect it with Python's standard-library `gzip` and `hashlib`; no
GitHub navigation or source execution is needed. The capture process ran with a macOS
network rule allowing only its new loopback PostgreSQL port. This is not a general sandbox.

## Algorithms and boundaries

- **A — `terms-v2`:** unchanged production lexical query builder, PostgreSQL search and
  protected-leader rerank. The paired baseline repeats the current path on the same snapshot.
- **B — `symbol-only-v1`:** issue-derived exact identifiers and paths, plus bounded token
  matches against persisted symbol and path metadata. It accepts at most eight identifiers,
  four paths and sixteen tokens, returns at most twenty candidates and applies a three-second
  PostgreSQL statement timeout. Token-shaped credential spans and untrusted-instruction
  lines are filtered defensively; this is not a complete secret or injection detector.
- **C — `lexical-symbol-rrf-v1`:** combine independent lexical and symbol lists with
  reciprocal rank fusion `sum(1/(60 + rank))`, deduplicate by chunk ID, reject conflicting
  fingerprints, and break equal scores by path, start/end line and chunk ID. Both inputs
  have a twenty-candidate budget and output is capped at twenty.
- **D — `lexical-symbol-context-rrf-v1`:** start from C, examine at most four anchors,
  take up to two immediate same-file predecessor/successor chunks per anchor and at most
  six additional nonblank chunks, then fuse the C list with the adjacency list using the
  same RRF. This second fusion can move an adjacent chunk ahead of an existing result;
  adjacency is not merely appended. These are source neighbors, not proven caller/callee
  relationships. Existing source chunks may already contain their enclosing function/class.

The context timeout uses transaction-local PostgreSQL statement timeouts and cooperative
wall-clock checks, not a hard limit on connection acquisition or all Python work. Failures
propagate; this evaluation does not silently substitute a successful baseline. Both
retrievers require caller authorization, recheck the published snapshot and repository
identity, scope database reads by tenant/repository/snapshot/commit, and validate chunk
metadata, source fingerprints and citation construction. The paired PostgreSQL capture
also rejected forged repository names, foreign tenant IDs and wrong commits.

This is not an application integration. The current `InvestigationEvidence` database
constraint permits `method = 'keyword'` only. Although experimental results use the same
`Candidate` and source fingerprint shape, persisting them under that method would conceal
their provenance. Actual experimental-method persistence, versioned manifest semantics,
authorization rechecks at publication and migration compatibility remain **unverified**
and must be designed before application integration. Existing `evidence-v1` behavior was
not changed or weakened.

## Paired development results

All values are in-sample. Recall, MRR and nDCG use only the 23 known positive ranges in
16 scoreable cases; three unlabeled cases are excluded from these metrics. Precision@5 is
not identifiable from incomplete labels: the macro lower/upper bounds over all 19 cases
are shown. No expected abstention is independently judged. The fixed per-case execution
order A, B, C, D permits PostgreSQL cache and ordering effects. Latencies are direct
retrieval only and are not API, worker, concurrent-load or customer latency estimates.

| Variant | Recall@1 / @3 / @5 / @10 | MRR | Known-label nDCG@10 | P@5 bounds | Median / p95 ms |
| --- | --- | ---: | ---: | --- | --- |
| A `terms-v2` | .375 / .500 / .5625 / .71875 | .5177 | .5469 | .126–.895 | 68.781 / 100.628 |
| B symbol only | .3125 / .375 / .4375 / .5625 | .3823 | .4250 | .074–.895 | 8.332 / 10.581 |
| C lexical + symbol RRF | .46875 / .625 / .6875 / .8125 | .6250 | .6472 | .137–.895 | 74.753 / 106.675 |
| D C + adjacency RRF | .250 / .5625 / .65625 / .78125 | .4731 | .5374 | .126–.895 | 79.634 / 110.975 |

All returned candidate citations/source slices were locally checked: A 298/298, B 325/325,
C 335/335, D 337/337. Candidate input totals across the 19 cases were 298 lexical and
325 symbol results for C and D; D generated 23 adjacent results. Per-case direct process
CPU totals were 44.370 / 69.531 / 84.070 / 148.117 ms for A/B/C/D. These omit PostgreSQL
server CPU. The largest observed increase in process high-water RSS during any single
case was 49,152 / 163,840 / 163,840 / 147,456 native macOS bytes respectively; because
RSS is a process-wide high-water mark, these are **not** isolated or total memory usage.
Database memory, storage, concurrency and production-scale resource costs are unmeasured.

At top ten, C improved three scored cases, regressed one and left twelve unchanged;
D improved two, regressed one and left thirteen unchanged. B improved three, regressed
five and left eight unchanged. Relative to A, C moved `chunk_python` from rank 17 to 1,
`persist_embedding` from 15 to 2, and `github_citation` from outside the top 20 to 10.
However, `verified_installations` fell from 10 to 19. For `repository_access`, neither
known range appeared in the top 20 of any variant. D moved `github_citation` from C's
rank 10 to rank 12 and lowered Recall@1 and MRR relative to A. These outcomes do not
prove that other returned items are irrelevant.

The existing query builder omits `repository` as a stop word in `repository_access`, and
the issue text does not name either labeled symbol; the omission is observed but its
causal contribution is not established. For `python_chunking`, the relevant chunk exists
and was per-query rank 10 but final rank 17 in A; B and C subsequently retrieved it at
ranks 2 and 1. For `citation_boundaries`, the labeled symbols are absent from issue text
and the A top ranks are tests/evaluation code; C recovered one label, while D pushed it
below ten. For `repository_access`, C's first result is an authorization test rather than
A's Alembic environment; both are unjudged, so this rank change is not itself an error.

Per-category Recall@10 for A → C is authentication 1.0→1.0 (n=1), authorization
0.5→0.25 (n=2), chunking 0→1 (n=1), citations 0→0.5 (n=1), dispatch 1→1 (n=1),
embedding 0.75→1 (n=2), evidence 0.5→0.5 (n=1), indexing 1→1 (n=3), reports 1→1
(n=1), synchronization 1→1 (n=1), and webhook 0.75→0.75 (n=2). These tiny categories
cannot support generalization. C's 0.09375 development Recall@10 gain does not meet the
independent-promotion requirement, and authorization regressed on this fixture.

## Reproduction and promotion

Use the documented [Phase 3A runner](phase3a-retrieval-benchmark.md#reproduction-and-metrics)
with `--experimental-phase3b` appended. It creates a fresh marked disposable PostgreSQL
cluster and retains the paired output outside the checkout. Its default Phase 3A mode is
unchanged. Before creating a separate holdout, obtain authorized pre-fix source and issue
contexts, exclude fixing patches from retrieval input, acquire independent blinded labels,
record disagreements, and freeze repository/issue-family-separated splits. See the
[human review protocol](phase3a-label-review.md).

The [Phase 3A promotion criteria](phase3a-retrieval-benchmark.md#phase-3b-candidate-and-promotion-gate)
are unchanged. The strongest development variant is retained for experimentation only;
none is production-qualified. Semantic options, their locally documented but unverified
licensing and unmeasured storage/compute trade-offs are in
[semantic preparation](phase3b-semantic-preparation.md).

## Regression evidence

The affected host selection passed **129 tests**, with **3 skips**: two opt-in capture
tests and one PostgreSQL-only retrieval test. The committed paired capture ran separately
against a real new PostgreSQL instance and passed **1 test**, including the scoped
negative checks. A second dedicated PostgreSQL selection passed **8 tests**, including
the seven fusion/context tests and the previously skipped PostgreSQL retrieval test.
These selections overlap and must not be added as independent totals. Ruff and
`git diff --check` passed. The first host selection had three setup errors because the
host environment lacked the pinned Tree-sitter modules; the rerun used the already
retained lock-verified local parser wheels and passed. One existing pytest `cache_dir`
configuration warning remains. No full backend suite was rerun in this phase.

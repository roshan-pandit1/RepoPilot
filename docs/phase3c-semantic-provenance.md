# Phase 3C: experimental semantic retrieval and evidence provenance

**Semantic quality BLOCKED.** A local CodeRank ONNX export exists, but the prior
approval covered only synthetic smoke inputs; the runtime is absent and real-source
embedding is not approved. No model was loaded and no embeddings were generated in
this phase. The [model assessment and optional acquisition proposal](phase3c-model-assessment.md)
records exact available artifacts, publisher license declarations, resource gaps and
the user-controlled approvals required. Controlled vectors are mechanical test data,
not a substitute for a real model evaluation.

## Experimental semantic and fusion contracts

`app.evaluation.phase3c_semantic` accepts an already-created query vector and an
explicit model identity. It never invokes a provider. It reuses exact pgvector cosine
search and the content-addressed embedding cache, validates dimensions, normalization,
model revision and representation contract, checks source fingerprints, and binds reads
to the tenant, repository, snapshot, commit and repository name. Missing, stale,
incompatible or incomplete embeddings fail explicitly. Searches cap results at 20,
snapshot chunks at 10,000, vector scalars at two million, and individual SQL statements
at three seconds. These are not hard whole-process memory or wall-clock limits.

The opt-in semantic-only `p3c-semantic-v1`, lexical/semantic
`p3c-lex-sem-rrf-v1` and lexical/symbol/semantic `p3c-lex-sym-sem-rrf-v1` variants
retain model identity and per-component ranks. Fusion uses bounded reciprocal-rank
fusion with deterministic source-position tie breaks; it rechecks every input candidate
against one scoped snapshot before returning results. Missing semantic input is an
error, not a silent lexical fallback. The caller must still authenticate, authorize and
recheck access before publication. These functions are not registered as production
investigation strategies. Existing adjacent-context expansion remains a separate
Phase 3B experiment.

## Evidence compatibility and limitations

Migration `0024` adds a job-bound manifest version, optional per-item source-free
retrieval provenance, and method values `keyword`, `symbol`, `semantic` and `fused`.
The default is still `evidence-v1` and `keyword`; the existing worker has no v2 writer.
For v1, the canonical digest and legacy current-snapshot missing-manifest exception
are preserved, while non-keyword methods or new metadata fail closed. For v2, the
digest binds the algorithm, item methods, contributor query IDs and ranks, and model
identity where relevant. Completed v2 reads require a valid manifest and durable,
non-revoked matching publication. Unknown algorithms fail closed. Empty semantic/fused
v2 results fail closed until a job-level model configuration can record their provenance.

The manifest version is selected on job insertion and cannot be updated through
ordinary SQL updates; PostgreSQL and SQLite test schemas include a trigger. This is
not protection against a database owner disabling the trigger, deleting/reinserting
records, or recomputing unsigned digests. The development Compose configuration uses
the PostgreSQL initialization user for the application; least-privilege application
and migration roles remain a production gate. V2 validates and hashes the recorded
provenance **claims**; it does not independently prove the model or ranks produced
the result. A future v2 writer must derive and verify those claims from the actual
embedding links and captured rankings, and map fusion's `lexical` contributor to the
stored `keyword` method without dropping model identity. No such writer is enabled.
The first validator draft rejected the colon in the existing local ONNX provider's
`revision:contract` version; a focused failing test reproduced that incompatibility,
and the version field now accepts the provider's existing representation.
The first full backend run also exposed one synthetic provider-harness failure: its
test database stopped at schema `0020` while the current ORM requires `0024`. The
guarded, mock-only harness explicitly permits reviewed `0024` and its fixture migrates
to that revision; intermediate `0021` and `0023` remain excluded. The network fence,
mock-only settings and real-provider guard were not relaxed.

Fresh PostgreSQL migration to `0024`, `0023 → 0024` upgrade, and Alembic drift checks
passed in two new local databases. A synthetic pre-upgrade v1 job, evidence row and
manifest preserved their selected fields and digest; normal updates worked and version
changes were rejected. The first migration-fixture attempt failed because a synthetic
timestamp without timezone was interpreted as local time while the expected digest
assumed UTC; the fixture was corrected to use an explicit UTC timestamp and rerun.
The real historical database was not migrated or modified.

## Repeated, counterbalanced development comparison

The frozen Phase 3A development cases and labels are unchanged. A new local PostgreSQL
snapshot used the same pinned Git source for the unchanged `terms-v2` baseline and the
existing Phase 3B lexical/symbol RRF candidate. Case order was seeded and shuffled;
variant order was counterbalanced. Each of 19 cases was run three times per variant,
for 114 total trials. Ranking was stable across repeats. First-pass timings are **not**
true cold-cache timings; indexing and other cases may already have warmed caches.

| Development metric | terms-v2 | lexical + symbol RRF |
| --- | ---: | ---: |
| Known-label Recall@1 / @3 / @5 / @10 | .375 / .500 / .5625 / .71875 | .46875 / .625 / .6875 / .8125 |
| MRR / known-label nDCG@10 | .5177 / .5469 | .6250 / .6472 |
| P@5 bounds, macro over 19 cases | .126–.895 | .137–.895 |
| File / symbol hit@10 | 13/16 / 13/16 | 15/16 / 15/16 |
| All 57 trials: median / p95 direct retrieval | 69.216 / 100.849 ms | 75.394 / 106.716 ms |
| First-pass median / subsequent-pass median | 69.216 / 69.167 ms | 76.847 / 74.571 ms |

The 1,899 result citations across repeated trials matched local Git source slices and
stored fingerprints; these are not live GitHub navigation checks. Process peak RSS was
151,257,088 bytes for the full test process, including fixture setup and verification;
it excludes PostgreSQL server memory and is not a semantic-model peak. Retrieval is
direct, not end-to-end, and the run is not a production load benchmark. The compressed
[raw repeated capture](../apps/api/evaluation/fixtures/phase3c-counterbalanced-development-v1.json.gz)
has SHA-256 `faefe1b4e0c7b4b086c721c3180c7f433b865f311e1d2105626d2b5f11a9b263`;
the uncompressed JSON SHA-256 is
`85f1f6337feb182a8ac60c8b79c554b0a5e80e9aab66f5e183f98b37358710ad`.

The lexical/symbol development candidate improved known-label top-ten recall for
`python_chunking`, `embedding_cache` and `citation_boundaries`, and regressed
`installation_enrollment`; `repository_access` remained missed. These are the same
in-sample results from Phase 3B. No semantic case can be classified as improved or
regressed because genuine semantic retrieval was not run. No inference latency,
embedding generation time, indexing throughput, vector storage or model memory
measurement is available. Unjudged results remain unknown rather than irrelevant.

Reproduce the counterbalanced lexical capture using the Phase 3A local runner with
`--experimental-phase3c`. The runner uses a fresh marked disposable PostgreSQL cluster
and a database-only macOS network rule. A prior stored Phase 3A report binds the earlier
implementation hashes; reproduce it from its recorded Git commit rather than weakening
that check after provenance code changes.

## Independent evaluation and promotion

Validation and holdout remain empty; independently reviewed labels: zero. Use the
existing [blinded review queue and protocol](phase3a-label-review.md) for new,
locally authorized pre-fix issue/source contexts. Fixing patches and post-fix source
must stay out of retrieval inputs, independent judgments and disagreements must be
preserved, and split identities and ground truth frozen before predictions are seen.
Previously examined development cases cannot become holdout cases. The Phase 3A
promotion criteria are unchanged; no semantic or hybrid candidate is promoted.

## Verification record

The full backend run on commit `80750052a30f6c35d587e7503a17d481849bc187` used
new disposable PostgreSQL databases and recorded **1,729 passed, 55 skipped, 0 failed,
0 errors**, with two existing warnings. The 55 skips comprise 13 real-worker opt-ins,
13 macOS sandbox opt-ins, 10 separately gated semantic PostgreSQL cases, 8 P191
PostgreSQL cases, 3 isolated synthetic-execution opt-ins, 3 benchmark captures,
2 parser-broker cases, 2 optional inference-dependency cases and 1 trusted-host-report
case. The ten semantic PostgreSQL cases were exercised separately with controlled
synthetic vectors in a **50-passed** semantic/provenance PostgreSQL selection. The
counterbalanced benchmark capture was also run separately and passed. These selections
overlap; they are not independent totals. Full Ruff and `git diff --check` passed.

The first full suite recorded **1,727 passed, 1 failed, 55 skipped** because the mock
provider fixture was still at `0020`; the reviewed `0024` fixture correction described
above was applied before the passing run. The first expanded PostgreSQL semantic and
provenance selection had two failures: a synthetic cross-snapshot setup attempted to
publish two snapshots for one repository, and the version trigger emitted a different
exception class on PostgreSQL than on SQLite. The fixture was corrected to use an
unpublished second snapshot and the PostgreSQL trigger now uses constraint SQLSTATE
`23514`; the complete selection was rerun successfully. These were retained failures,
not skips. The database was disposable and no historical database was modified.

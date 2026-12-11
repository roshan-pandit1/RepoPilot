# Phase 3D: model qualification and proposed execution

This was the pre-approval proposal. The user subsequently approved its exact
model and source scope, and the local experiment was completed; see the
[approved experiment results](phase3d-approved-minilm-results.md). Those
development results do not constitute independent semantic accuracy. The
production retrieval default remains `terms-v2`; the
evidence-v2 production writer remains disabled. The 19 existing cases are
development data, with zero independent labels, validation cases or holdout
cases. The original Phase 3A promotion criteria remain unchanged.

## Recommended initial experiment

Use the original publisher's
[`sentence-transformers/all-MiniLM-L6-v2`](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/blob/855bcf54d21334332f75db10bdd48970ff0ef547/README.md)
at immutable revision `855bcf54d21334332f75db10bdd48970ff0ef547`. The publisher
declares Apache-2.0. This is a compact general-language encoder, not a proven
code-search model. Its [FP32 ONNX artifact](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/blob/855bcf54d21334332f75db10bdd48970ff0ef547/onnx/model.onnx)
is listed as 90.4 MB with SHA-256
`6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452`.
The same-revision tokenizer is listed at approximately 466 kB; its exact digest
has not been independently pinned. Acquire only the explicitly listed model,
tokenizer and required license notices after approval, establish the tokenizer
digest against an authenticated publisher reference before use, and fail closed
if the identity cannot be established. Publisher license declarations are not
independent legal clearance of training data or redistribution.

The retained third-party CodeRank ONNX alternative is 547,637,263 bytes, with
768 dimensions and an adapter cap of 512 tokens. The
[upstream publisher](https://huggingface.co/nomic-ai/CodeRankEmbed) and the
[third-party export](https://huggingface.co/zuliaio/coderankembed-onnx/tree/72d8b338380c0b83d02b1e38b40b7b778c1c8703)
declare MIT. The export's exact upstream revision and numerical equivalence are
not established. Its locally observed SHA-256 values and resource limitations
are recorded in [Phase 3C](phase3c-model-assessment.md). Do not execute remote
model code or call this export equivalent without separate verification.

## Proposed runtime and boundaries

The existing optional `local-embeddings` lock resolves ONNX Runtime 1.31.1,
tokenizers 0.23.3 and NumPy 2.5.4. The lock contains arm64 wheels for macOS
and Linux, but actual runtime/platform compatibility is not yet qualified.
Provision only the locked dependencies in an isolated environment after approval;
the existing application environment and production configuration remain
unchanged. No hosted inference, arbitrary repository execution, provider fallback
or model-supplied Python is permitted. Verify artifact hashes and ONNX graph
signature before inference. The current adapter has a batch limit of eight,
two CPU intra-op threads, one concurrent local inference slot, right truncation
to 256 tokens, attention-mask mean pooling and L2 normalization. The query and
document have no prefixes for MiniLM. Its ten-second `session.run` cancellation
is not a hard process deadline; there is no hard full-process memory ceiling.
Measure resident memory and enforce any operator-approved process controls in the
experimental environment; do not represent sampled RSS as a hard limit.

The artifact is 90.4 MB on disk before runtime, tokenizer, locked dependency,
database and vector storage. Actual resident memory, throughput, query latency
and vector-index size are unknown. Budget disk for both cached and installed
wheels as well as the model, use a bounded disposable database and stop the run
on resource exhaustion; no unmeasured upper bound is claimed. The MiniLM token
cap is supported by the publisher's [sequence configuration](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/blob/855bcf54d21334332f75db10bdd48970ff0ef547/sentence_bert_config.json).

## Exact requested scope after approval

1. Acquire the pinned MiniLM ONNX artifact, same-revision tokenizer and license
   notices only, plus the locked local runtime dependencies. Do not acquire
   additional model weights or execute model repository code.
2. Run the existing two explicitly synthetic smoke inputs, graph and tokenizer
   checks, and runtime/telemetry checks in an isolated local environment.
3. Subject to the existing real-source approval guard and its required controls,
   process **only** the frozen local RepoPilot development snapshot at commit
   `30705da4c044192cab4ac207e253ab8e8a1bd100` and its 19 existing issue
   queries. The Phase 3A capture reported 104 files and 889 chunks; verify the
   actual inventory and fingerprints again before processing. No historical
   customer data, other repositories, hosted services or production databases.
4. Record source and model fingerprints, representation contract, token
   truncation, failures, cold/warm inference time, peak RSS and vector storage.
   Run all five variants with the same inputs and counterbalanced ordering,
   retain raw rankings, and keep unjudged relevance separate. These results
   remain in-sample development measurements, not independent accuracy.

This proposal itself neither grants approval nor overrides the existing
fail-closed real-source inference boundary. If the guard's separately required
approval and controls cannot be satisfied, source processing remains blocked.

## Independent qualification

The [review protocol](phase3d-independent-review.md) and [blank template](phase3d-reviewer-template.md)
provide a blinded workflow. They contain no invented case, source or human
judgments and need authorized issue/source material, rights review and actual
independent reviewers before they form a shareable case packet. The existing
case-specific importer does not automatically ingest this generic template.
Do not move development cases into held-out splits or expose rankings before
labels and splits are frozen. No candidate is eligible for promotion until the
unchanged independent-evaluation, citation, latency and regression gates pass.

## Model-independent implementation and checks

`app/evaluation/phase3d_comparison.py` extends the counterbalanced timer to
five variants using already supplied query vectors. It performs no model or
provider calls. Missing vectors or semantic retrieval failures fail the run
instead of silently substituting lexical results. Direct retrieval timings
exclude query embedding. The caller must independently verify source/citation
integrity, vector identity and query correspondence, and protect raw outputs;
this adapter does not itself produce a complete quality report or prove that a
model ran. Its returned candidates omit per-source fusion ranks, so they are not
an evidence-v2 writer. That writer remains disabled.

A disposable PostgreSQL/pgvector test executed the five variants with
developer-authored fixed vectors. A separate test mapped actual synthetic
lexical/vector fusion results into test-only evidence-v2 rows, re-opened a
superseded snapshot with valid publication, validated citations and source
identities, and detected a changed recorded candidate rank. These mechanics are
not model inference or evidence of semantic quality. Checks were run on the
working tree based on `b7a723e`:

- Isolated network-disabled locked backend selection: **96 passed, 7 skipped**.
  The skipped cases were two optional inference-dependency tests, four
  PostgreSQL-only tests, and one migration test requiring a specific disposable
  PostgreSQL naming contract. The four PostgreSQL-only cases were subsequently
  run separately: **4 passed**. The 0023-to-0024 migration was separately
  checked as described below; this does not claim that the specific skipped
  0007 migration test ran.
- New synthetic PostgreSQL comparison and v2 tests: **2 passed**. The
  Git-dependent citation test, run separately with its source repository
  available: **1 passed**. The separate selections do not overlap the 96
  passing tests above. Ruff passed. The known pytest `cache_dir` warning
  remains. Full backend suite was not rerun in this phase.
- Fresh migration through `0024`, `0023 → 0024` upgrade and both Alembic drift
  checks passed against newly created PostgreSQL databases. The upgrade
  preserved a synthetic legacy v1 evidence/manifest and an existing synthetic
  investigation request mapping; the v1 digest and version-immutability
  checks passed. The original historical database was not migrated; a full
  `0014 → 0024` historical restore was not performed in this phase.
- An initial host selection produced **92 passed, 7 skipped, 1 failed** because
  NumPy was absent from that host environment. An initial isolated-container
  selection produced **95 passed, 7 skipped, 1 failed** because its deliberately
  limited mount omitted Git metadata needed by the citation test. The final
  selections above supply NumPy in the locked test image and run the Git test
  on the host. Neither failing test was removed or weakened.

The copied migration helper initially retained a Phase 3C artifact path and
overwrote two earlier generated comparison JSON files. Their deterministic
prior contents were restored to the previously recorded 1,208-byte form; the
new comparisons were retained separately. Their filesystem modification times
changed. The final migration run used a corrected new artifact directory and
stopped its owned PostgreSQL process. This mistake did not target a historical
database. See the final execution report for local artifact locations.

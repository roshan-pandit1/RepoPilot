# Phase 3B semantic retrieval preparation

This is an offline architecture assessment. No model was downloaded or loaded,
no embedding was generated, and no external service was contacted for it.
The experimental symbol/context candidates are separate from semantic retrieval;
investigation `terms-v2` remains the production default. Semantic relevance,
indexing cost and query latency are **not measured** in this phase.

## Existing implementation

The repository contains a pgvector cosine search path in
[`semantic_search.py`](../apps/api/app/modules/ingestion/semantic_search.py),
embedding persistence in
[`embedding_store.py`](../apps/api/app/modules/ingestion/embedding_store.py),
and an opt-in local ONNX adapter in
[`local_embeddings.py`](../apps/api/app/modules/ingestion/local_embeddings.py).
The standalone code-search path is distinct from investigation retrieval;
its existence does not establish that semantic search improves `terms-v2`.
The exact vector search disables index scans for its baseline, validates vector
dimensions and finite values, checks snapshot/repository/tenant ownership,
rejects incompatible embeddings and checks linked source fingerprints and
commit-pinned citations. **The caller still owns authentication and
authorization.** Existing relational constraints and predicates do not by
themselves establish production-grade isolation or operating-system isolation.

The embedding cache is scoped by tenant and repository, content hash, provider,
model, version and dimensions. It also checks full model revision,
representation contract and normalization; a chunk link binds the source
fingerprint. Reuse across tenants or repositories is not implied. The local
adapter pins model and tokenizer file hashes, revision, tokenization, pooling,
normalization, runtime versions and input contract. An operator-supplied revision
and matching file hash identify selected bytes, but do not independently prove
the export's claimed upstream model provenance or numerical equivalence.

## Candidate models and licensing

The following dimensions are visible in the current adapter for the first two
rows. License descriptions and all claims about upstream releases below are
**UNVERIFIED IN PHASE 3B**: they are historical assertions in
[`vector-search-foundation.md`](vector-search-foundation.md), not a new review
of upstream license files, redistribution rights, model weights or data terms.
Before any acquisition or deployment, review the exact artifact and its license.

| Candidate | Dimensions | Locally recorded license claim | Current implementation status |
| --- | ---: | --- | --- |
| CodeRankEmbed | 768 | MIT, unverified this phase | Allowlisted local ONNX adapter; selected export provenance and upstream parity still need verification. |
| all-MiniLM-L6-v2 | 384 | Apache-2.0, unverified this phase | Allowlisted local ONNX adapter; general-language baseline rather than a code-specific quality claim. |
| Jina embeddings v2 base code | 768, prior documentation only | Apache-2.0, unverified this phase | Research candidate only; not supported by the current local adapter. |

No model should be activated solely on the strength of this table. An operator
must separately authorize any artifact acquisition and exact configuration, and
verify license, tokenizer, artifact provenance, hashes, and inference behavior.
Reviewed source must not be sent to a hosted model. Any real-source inference
remains subject to the existing approval boundary and is not authorized here.

## Capacity and performance planning

For float32 values, the vector payload alone is roughly `4 × dimensions` bytes
per stored vector: 3,072 bytes at 768 dimensions and 1,536 bytes at 384
dimensions. At one million distinct vectors that is approximately 3.072 GB or
1.536 GB respectively in decimal units, **before** PostgreSQL row headers,
TOAST, indexes, cache links, WAL, replicas, backups and filesystem overhead.
These are arithmetic estimates, not measured database sizes. Tenant/repository
isolation and different model contracts can prevent cache sharing and increase
storage. Quantization or ANN indexing would change the calculation and need
separate implementation and measurement.

Actual index duration, CPU and memory peaks, vector-query p50/p95, cache hit
rate, concurrency, backup size and cost per review are **not measured**. Measure
them against an explicitly authorized corpus and hardware before any capacity or
pricing claim. The existing exact search caps its validation scan and returns
explicit failure for incomplete or incompatible embeddings. No ANN index is
assumed. Any future HNSW/IVFFlat option needs a tenant-filtered recall comparison
against the exact baseline, model/dimension-specific isolation, query-plan
inspection and bounded resource tests.

## Later evaluation and promotion

First create independently reviewed, repository-disjoint validation and
sealed holdout data with pre-fix source identities and frozen labels. Keep
fixing patches and labels outside query inputs. Freeze the candidate model,
artifact hashes, preprocessing contract, candidate budgets, ranking and
fallback policy before holdout execution. Evaluate paired lexical, semantic
and fused results on the same scoped snapshot; preserve unknown labels, check
all evidence/citations and measure actual compute, indexing and query latency.
The existing heldout scorer can assess supplied captures, but it cannot prove
independent reviewers or authenticate the origin of captures by itself.

The [Phase 3A promotion gate](phase3a-retrieval-benchmark.md#phase-3b-candidate-and-promotion-gate)
is unchanged: at least 30 independently adjudicated holdout issues across at
least five unrelated repositories, two independent reviewers and documented
adjudication; paired Recall@10 improvement of at least 0.05, nonnegative MRR
change and a positive lower 95% repository-cluster bootstrap bound; zero
source/citation or tenant-scope regressions; p95 direct-retrieval latency no
more than 25% above baseline; and no material adjudicated per-category
regression. These are prospective engineering gates, not validated commercial
targets. Until they are met, do not promote a candidate over `terms-v2`.

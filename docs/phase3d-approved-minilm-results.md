# Phase 3D: approved MiniLM development experiment

The user approved this exact local model and frozen development source scope.
The experiment completed in a disposable PostgreSQL database and a macOS
sandbox denying outbound connections except to that database's loopback port.
IPv4 and IPv6 denial canaries passed. The existing P19.2 patch/report guard was
not changed; it is not an embedding-approval ledger. No hosted inference or
repository code execution was used. `terms-v2` remains the production default;
the production evidence-v2 writer remains disabled.

## Artifact and runtime

The original publisher's `sentence-transformers/all-MiniLM-L6-v2`, immutable
revision `855bcf54d21334332f75db10bdd48970ff0ef547`, declares Apache-2.0 in
its [model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/blob/855bcf54d21334332f75db10bdd48970ff0ef547/README.md).
The ONNX model was 90,405,214 bytes, SHA-256
`6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452`.
The tokenizer was 466,247 bytes, SHA-256
`be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037`,
and matched publisher Git blob `cb202bfe2e3c98645018a6d12f182a434c9d3e02`.
The owner-only acquisition manifest records pinned metadata and hashes for
the other approved configuration and license files. Publisher license
declarations are not independent legal clearance.

The actual experiment used native macOS arm64 Python 3.14.10, ONNX Runtime
1.31.1, tokenizers 0.23.3 and NumPy 2.5.4 from the locked dependency set.
CPUExecutionProvider, 384 dimensions, 256-token right truncation, masked-mean
pooling and L2 normalization were used. The model's three int64 rank-two
inputs and 384-dimensional `last_hidden_state` output, tokenizer special IDs,
artifact hashes, and two synthetic smoke inputs were checked before source
input. The Docker Linux arm64 runtime separately passed the synthetic smoke;
the experiment itself used native macOS. No numerical-equivalence claim is
made for any third-party model export.

## Scope, generation and integrity

The source commit was `30705da4c044192cab4ac207e253ab8e8a1bd100`, tree
`beac4e3116133a810f679761e17a7441fa77c2d7`, with the frozen 19 development
queries. The same 104 selected Python files and 889 chunks as the earlier
Phase 3C capture were present. Of these chunks, **343 were blank** and were
not embedded, leaving **546 nonblank chunks**, with 540 unique cached vectors
and 546 source-fingerprint-bound links. One planned Python file was excluded
by the existing source screening; the capture records 113 tree paths not
selected or screened, including configuration, non-Python and reference files.
The 104-file corpus matches Phase 3C, but blank chunks were not semantic
candidates. Pattern-based secret screening is not comprehensive and does not
prove that every possible credential was absent.

The embedding job completed in 10.547 seconds, or 51.77 nonblank chunk links
per second for this run; this includes worker and database overhead and is not
a general throughput claim. It produced no missing embeddings. A second
embedding job reused the cache while model calls were forbidden by a test
instrument, with no extra cached vectors. **198/546 chunks** exceeded the
256-token limit and were truncated; **0/19 queries** exceeded it. PostgreSQL
reported 833,760 bytes for vector columns only, excluding row, index and
database overhead. Process peak RSS reported by `getrusage` was 903,299,072
bytes, including setup and all experiment phases. It excludes database memory
and is not a hard process-tree ceiling. The launcher's separate RSS watchdog
was sampled and monitored only the capture process. Query embedding alone had median **65.37 ms** and p95
**67.94 ms** over 19 queries. No model usage price or paid-service cost is
claimed.

The private metadata-only capture contains 285 counterbalanced direct trials
(19 cases × five variants × three rounds), plus 95 one-round end-to-end trials.
All **5,319 direct** and **1,773 end-to-end** returned citations were checked
against source bytes, file SHA-256, snapshot ownership, chunk fingerprints and
line ranges. These checks do not establish relevance or safety of the source.
The capture's SHA-256 is
`41ad87bad1a2f68c2f5e1f2b6fb4ab4b7e96fe794cef2e04c9b1ba6d9d2af9b7`.

## Development results

The 19 cases are in-sample, developer-authored, and have incomplete relevance
labels: 16 cases contain 23 known positive ranges. Unjudged chunks are not
negative labels. These scores are not independent accuracy or evidence of
general improvement. MRR and nDCG use the existing known-label top-10 scorer.

| Variant | R@1 | R@3 | R@5 | R@10 | MRR | nDCG@10 | Direct median / p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| terms-v2 | .375 | .500 | .563 | .719 | .518 | .547 | 70.39 / 102.41 |
| Lexical + symbol | .469 | .625 | .688 | .813 | .625 | .647 | 75.97 / 109.12 |
| Semantic only | .344 | .469 | .688 | .750 | .603 | .577 | 102.42 / 128.16 |
| Lexical + semantic | .531 | .625 | .750 | .844 | .704 | .713 | 176.31 / 210.78 |
| Lexical + symbol + semantic | .500 | .719 | .781 | .844 | .676 | .700 | 181.32 / 215.16 |

P@5 lower–upper bounds respectively were .126–.895, .137–.895,
.158–1.000, .168–1.000 and .168–1.000. File hit@10 was .813, .938,
.938, .938 and 1.000; symbol hit@10 was .813, .938, .875, .938 and .938.
These bounds remain wide because relevance is incomplete. Abstention was not
evaluated.

Semantic-only / lexical+semantic / three-way median end-to-end times were
169.00 / 244.29 / 249.50 ms; corresponding p95 values were 192.45 / 290.22 /
291.50 ms. Each semantic end-to-end trial generated a fresh query embedding,
verified it matched the precomputed vector within tolerance, and then retrieved
using the matching precomputed vector. These are one trial per case, exclude
network and client overhead, and include the equivalence check. Direct SQL
execution median/p95 was 64.93/68.09 ms semantic-only, 134.20/165.48 ms
lexical+semantic and 138.04/168.31 ms three-way. These are sums of all
application SQL execution in each trial, not vector-scan-only measurements.

Known-label examples relative to lexical+symbol: `repository_access` improved
from no hit in the first ten to both known ranges in the first ten for
semantic-only, but three-way fusion still had no top-ten hit. For
`installation_enrollment`, semantic-only and both semantic fusions put a known
range first; lexical+symbol's first known hit was sixth. `citation_boundaries`
had no top-ten hit in semantic-only or lexical+semantic; three-way's first was
seventh versus tenth for lexical+symbol. `python_chunking` had its first known
hit at rank two for semantic-only, rank four for lexical+semantic, and rank one
for three-way, versus rank one for lexical+symbol. These observations do not
establish why ranks changed, or whether unjudged results are irrelevant.

## Evidence-v2 and verification

An isolated **test-only** mapping of a real lexical+semantic result recorded
20 evidence rows with actual model identity and observed contributor ranks,
source fingerprints, final ranks and an evidence-v2 manifest. The capture
verified it on a superseded snapshot with valid publication, then rejected a
tampered contributor rank. Manifest validity does not independently prove
model execution, and no application production writer was enabled.

The full backend suite at commit `2f976f44ef0b4638e7ae8a3a9facf5f7796fd911`
reported **1,736 passed, 58 skipped, zero failures and errors**. Skips comprised
13 real-worker opt-ins, 13 macOS parser sandbox opt-ins, 12 explicitly marked
PostgreSQL captures, eight P191 PostgreSQL checks, three isolated synthetic
executions, three Phase 3A captures, two parser broker checks, two optional
local-runtime checks in the backend image, one real model capture opt-in, and
one trusted-host report. The approved capture separately passed **1 test**.
The full network-disabled embedding-runtime file passed **12 tests** and
skipped three PostgreSQL-only tests; a separate disposable PostgreSQL run of
those three and a concurrency neighbor passed **4 tests**. Another PostgreSQL
semantic, provenance, historical-readability and citation selection passed
**79 tests**, including explicitly opted-in vector cases. The P19.2
synthetic guard selection passed **43 tests**. These selections overlap the
full suite. No full historical `0014 → 0024` restoration was run during this
experiment.

The blinded [review protocol](phase3d-independent-review.md) still needs new
authorized cases, rights review, independent reviewers, adjudication and frozen
validation/holdout splits. Independent labels remain **zero**. Candidate
promotion and MVP release remain **NO_GO**.

# Phase 3C: model and acquisition assessment

No real-source model inference was performed in this phase. Existing experiment
code accepts already-created vectors; its controlled synthetic-vector tests are
mechanics checks, not semantic relevance, indexing throughput or model-cost
measurements. `terms-v2` remains the production default.

## Locally retained CodeRank export

An existing third-party CodeRank ONNX export and tokenizer were found locally;
no model download was performed. The model is 547,637,263 bytes with SHA-256
`12ba359756210927940f8a9ec569cc7d6d6f091e7fcfae6cbe09bba6aab8830d`;
the tokenizer is 711,650 bytes with SHA-256
`ea725c60b9022a7a491ffc348b5622a199853c806d625f673d0e2ebf1c3b5312`.
Both were observed as owner-only files and not symlinks. The
[Nomic CodeRankEmbed card](https://huggingface.co/nomic-ai/CodeRankEmbed)
declares an MIT license, a 137M-parameter code-retrieval bi-encoder and a
query instruction prefix. The
[third-party export at revision `72d8b338380c0b83d02b1e38b40b7b778c1c8703`](https://huggingface.co/zuliaio/coderankembed-onnx/tree/72d8b338380c0b83d02b1e38b40b7b778c1c8703)
also declares MIT and lists the ONNX export and tokenizer. Publisher license
declarations are not independent legal clearance of weights, training data or
redistribution. The exporter does not establish the exact upstream Nomic revision
or numerical equivalence of the export. Do not execute upstream remote model code.

Prior approval and a reported local CPU smoke test applied to two explicitly
synthetic inputs only. They do not authorize embedding an actual repository.
The prior isolated ONNX runtime is unavailable and the current project interpreter
lacks ONNX Runtime, tokenizers and NumPy. Model availability therefore does not
constitute an approved, runnable configuration for real-source evaluation. Obtain
separate approval for exact source scope and inference controls, verify model/export
provenance and parity, and provision the pinned runtime without weakening the existing
real-source inference guard before any such run. No source is to be sent to hosted AI.

The current adapter caps CodeRank input at 512 tokens, uses a 768-dimensional
representation and CPU execution. The upstream card advertises a longer context;
that does not change this adapter's bound. Indexing throughput, real query latency,
peak memory under the actual workload and cost are unmeasured.

## Optional future acquisition proposal — not authorized or executed

For a smaller, general-language comparison rather than a code-specific quality
claim, consider the official `sentence-transformers/all-MiniLM-L6-v2` at immutable
revision `855bcf54d21334332f75db10bdd48970ff0ef547`, using its
[FP32 ONNX model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/blob/855bcf54d21334332f75db10bdd48970ff0ef547/onnx/model.onnx)
and tokenizer from that same revision. The publisher reports Apache-2.0 and 384
dimensions in its [model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/blob/855bcf54d21334332f75db10bdd48970ff0ef547/README.md).
The model page lists 90.4 MB and SHA-256
`6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452`;
the repository listing reports a roughly 466 kB tokenizer. Verify the tokenizer's
exact digest, model signature, runtime compatibility, license notices and terms
before use. Storage and runtime memory/latency have not been measured locally.

This is a proposal, not permission to download or install anything. Any model or
runtime acquisition and any real-source inference need the user's separate
approval. Even an approved acquisition would not approve source processing.

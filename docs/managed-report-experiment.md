# Managed investigation reports

## Provider decision

Qualify OpenAI Responses with `gpt-5.6-terra` first. RepoPilot already validates this model's strict JSON response, checks evidence against the authorized snapshot, and reconciles usage in a job-bound ledger. The three synthetic cases test citation discipline, competing explanations and abstention. Neither candidate has a measured diagnostic-quality score on these cases.

| Candidate | Fit and account availability | Published standard USD per million input / output tokens | Privacy, timeouts and spend |
|---|---|---|---|
| OpenAI `gpt-5.6-terra` | Reasoning, strict structured outputs, 1,050,000-token context and the existing Responses adapter. The model card lists paid API tiers. This project’s entitlement is unknown. | $2 / $12. Cache writes cost 1.25 times ordinary input. | Project and key spend controls may lag. The client can close a synchronous connection. A lost response leaves billing uncertain. |
| Anthropic `claude-sonnet-5-5` | Reasoning, structured JSON and a 1M-token context. A Messages adapter, model allowlist, validation and accounting qualification would be required. This organization’s entitlement is unknown. | $2 / $10. | The SDK supports configurable timeouts and retries. An evaluation would disable retries and treat local cancellation as an uncertain remote outcome. Organization and workspace spend limits are available. |

Provider comparison uses published documentation. No provider account or inference endpoint was queried. [OpenAI model card](https://developers.openai.com/api/docs/models/gpt-5.6-terra.md), [OpenAI spend limits](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform), [OpenAI cancellation](https://developers.openai.com/api/docs/guides/background), [Claude model specifications](https://platform.claude.com/docs/en/models/overview), [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs), [Claude timeouts](https://platform.claude.com/docs/en/api/sdks/python), [Claude spend limits](https://platform.claude.com/docs/en/api/rate-limits).

OpenAI excludes API content from training by default. Standard abuse monitoring may retain prompts and outputs for up to 30 days, with exceptions. The proposed foreground request uses `store=false` and 30-minute minimum cache retention. Encrypted cached tensors may persist for up to 24 hours. Zero data retention requires account-specific approval. Anthropic likewise excludes commercial API content from training by default and normally deletes inputs and outputs within 30 days, with exceptions for safety, law and specific agreements. Confirm the actual project’s terms before disclosure. [OpenAI data controls](https://developers.openai.com/api/docs/guides/your-data), [Anthropic retention](https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data), [Anthropic training policy](https://privacy.claude.com/en/articles/7996868-is-my-data-used-for-model-training).

## Proposed external scope, pending qualification

Use one disposable project and synthetic tenant. The fixture manifest at `apps/api/evaluation/fixtures/local-report-v1/manifest.json` has SHA-256 `b8fb78579d066973464c13044a7d97dac9d9a6b44bac6fd4ada0f1d4c0e17caf`. Bind an independently reviewed payload digest to each newly allocated experiment, report job, snapshot, model and billing project. A previous local approval has no authority to disclose data externally.

| Case | Issue title | Issue body | Sanitized source permitted |
|---|---|---|---|
| exact_function | process_sync fails | The named function is involved. | src/tasks.py lines 1–4 |
| ambiguous | Repository access is unavailable | Several modules may be involved. | src/tasks.py lines 1–4 and src/other.py lines 1–2 |
| no_evidence | No indexed source found | Empty | None |

The wire payload also contains the shared instructions, strict schema, synthetic repository and issue identifiers, frozen timestamps, job-derived evidence identifiers, paths, ranges and synthetic citation links. Inspect the exact bytes before approving. Developer answer keys stay with the evaluator. Real repository contents, sessions, comments, labels, and arbitrary attachments fall outside this scope.

Use one foreground generation per case, serially, with zero retries, no tools and no fallback. Set caps of 4,096 verified input tokens and 1,024 output tokens including reasoning, plus the existing 8,192-byte request limit. Require a 30-second wall-clock deadline per send, ten-second I/O timeouts and approval expiry within 30 minutes. Stop on changed identity or bytes, uncertain billing, invalid output, refusal, timeout, revocation or cap violation. An uncertain send spends its one use. The ordinary worker remains in mock mode.

At the published uncached rate the three full token allowances cost $0.061440. Charging the cache-write multiplier to every input token brings generation to $0.067584. Current code ceiling **$0.10 total** including all fees and any token-count calls. A count requires its own authorization and disclosure review, up to one per case, with zero retries. No count is implicit in a generation approval. The exact account charges and enforceable reservation bounds are unresolved.

Record returned model, usage, reconciled charges, elapsed time, job attempts, response validation, commit and citation bindings, terminal state, report readback and browser reopening. Score uncertainty, unsupported claims and diagnostic usefulness separately from deterministic validation. The no-evidence case must return zero source hypotheses and identify missing information. Record reviewer provenance for qualitative judgments.

## Current qualification boundary

The managed executor supports the three frozen cases in the table above. `managed-synthetic-review-v2` pins the fixture manifest, exact issue and file bytes, sanitized excerpts, snapshot, job, experiment, source commit, evidence IDs, wire request digest and model settings. The unique ordered path list selects the proposed fixture during review. Before generation the worker must also reproduce the exact approved issue and evidence bytes. Changing the input, output schema or reasoning configuration invalidates the hashes. Keep the earlier `signature_exact` exercise outside this experiment. Never reuse an earlier disclosure, simulated count or approval.

The count projection contains the model, instructions, input, strict text format, low reasoning effort and disabled truncation. The generation digest also covers the 1,024-token limit, default tier, 30-minute cache policy and `store=false`. Both sends disclose data. Each needs its own current, one-use authorization bound to the account, project, tenant, experiment, job and snapshot. Count approval precedes generation approval. Fake counts exercise the checks but cannot establish real token totals. Consult the [count endpoint](https://developers.openai.com/api/reference/resources/responses/subresources/input_tokens/methods/count) and [generation endpoint](https://developers.openai.com/api/reference/resources/responses/methods/create).

### Schema and ownership

Migration 0013 introduced the independent external count ledger after 0012's simulated counter. The old equality check restricted execution to the last schema reviewed for that ledger. The current isolated executor still requires a dedicated loopback PostgreSQL target and a single exact head. It checks the connected database and revision 0028, required columns, named state checks, validated composite foreign keys with their ordered columns and targets, and one-use uniqueness. A future head needs review. These checks cover the accounting and approval contract, not arbitrary DDL tampering. Fresh migration and upgrade through 0013, 0026, 0027 and 0028 must also pass Alembic drift. No production migration or change to historical replay tools is required.

### Cost and stopping rules

The current guard limits the three cases to 100,000 microdollars and grants no permission to spend. Treat the following as separate calculations.

| Calculation | Per generation | Three generations |
|---|---:|---:|
| Published standard, uncached | $0.020480 | $0.061440 |
| Published standard, all input charged as 30-minute cache writes | $0.022528 | $0.067584 |
| Existing conservative rate policy, 4,096 input and 1,024 output tokens | $0.042804 | $0.128412 |
| Required stress capacity with a hypothetical zero count fee | $0.051793 | $0.155379 |

The [model card](https://developers.openai.com/api/docs/models/gpt-5.6-terra) sets the long-context threshold above 272,000 input tokens. RepoPilot retains long-context and regional allowances in its existing conservative rates. They do not predict the invoice for a short request. The guard adds the reviewed count-fee bound to each generation reservation, compounds two additional 10% stress allowances and rounds each job up. It rejects the batch before any external count, even with zero fees. This check calculates capacity. It does not reserve money across projects. The existing ledger locks the individual experiment and job, records the sent marker with approval consumption, and retains the full reservation when usage is uncertain. Neither a notification nor a [provider hard limit with enforcement delay](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform) guarantees the ceiling.

Both real pricing checks remain closed. Before reconsidering live execution, verify project access, binding prices, count fees, the count-to-generation token bound, storage and retention terms, and the project's spending controls. Any narrower pricing policy needs separate review and tests. Ordinary workers cannot initiate paid requests. External disclosure and generation would still require distinct approvals.

### Preliminary project review and proposed $0.20 ceiling

Fill the [redacted project worksheet](managed-project-evidence.template.md) in a private location outside Git. No approved project, entitlement or billing record is on file. The [counting guide](https://developers.openai.com/api/docs/guides/token-counting) describes matching request inputs. It does not establish an account-specific fee. Verify the fee bound for the entire submitted body, including a count that returns more than 4,096 tokens. Do not use a local token estimate to price that count.

Let `F` be a verified uniform upper bound in integer microdollars per count including any minimums, premiums and failure charges. Assuming the reviewed generation terms fit the existing 42,804-microdollar bound, capacity required is `3 × ceil((42,804 + F) × 121 / 100)`. This retains both stress allowances. Values below describe arithmetic scenarios only.

| F per count | Per job after rounding | All three | Fits proposed total | Fits test job cap of $0.060000 |
|---:|---:|---:|---|---|
| $0.000000 | $0.051793 | $0.155379 | yes | yes |
| $0.006782 | $0.060000 | $0.180000 | yes | yes |
| $0.006783 | $0.060001 | $0.180003 | yes | no |
| $0.012291 | $0.066665 | $0.199995 | yes | no |
| $0.012292 | $0.066667 | $0.200001 | no | no |

A $0.20 ceiling would require separate approval. Every lower cap still applies. The actual cost and maximum reservation remain unknown until all applicable terms are verified. Stop if any premium or uncertainty falls outside the reviewed bound.

For the three frozen cases, the additional PostgreSQL check runs within the existing count and send transactions. A transaction-scoped advisory lock serializes registration in one dedicated database. Each external count row binds the ordered three-job roster, database, tenant, account and project hashes, price policy and count bound to the exact count, generation and review hashes. It holds the stressed cost of the entire slot for the batch lifetime, including after interruption. Individual generation reservations continue to account for the same generation at job level. Do not add them a second time or pool across databases. No worker holds the advisory lock across HTTP.

1. Review fresh private bytes for `exact_function` first. Separate authorization is required for one POST to `https://api.openai.com/v1/responses/input_tokens`. Stop if the fee is uncertain or the count cannot bound generation input to 4,096 tokens.
2. Only after independent fee confirmation and separate authorization may one POST to `https://api.openai.com/v1/responses` proceed. Keep strict JSON, low effort, no tools, no fallback, disabled truncation, 1,024 output tokens including reasoning, `store=false`, the 30-second deadline and zero retries.
3. Stop for review of the persisted output, citations, browser reopening, actual usage and billing. A receipt digest ties that review to the job and report. The ledger's conservative usage calculation cannot establish the provider's invoice. Each later case needs its own explicit release covering all reviewed predecessor receipts. The only subsequent order is `ambiguous`, then `no_evidence`.

No live release mechanism is active. Both pricing checks reject live operation, the independent $0.10 check still applies, and the reviewed release lookup returns no grant. A successful count alone leaves its fee uncertain. A trusted account match and documented fee reconciliation are required before execution. Never edit a row to assert payment or fabricate a receipt.

### Qualification procedure

Use disposable PostgreSQL and a dedicated private Redis instance. Run the managed synthetic, executor, count, schema, pricing, HTTP deadline and real-report foundation tests. For the queue tests set `REDIS_URL` to a fresh `redis+socket://` URL, `REPOPILOT_MANAGED_REDIS_SOCKET` to its absolute socket path and `REPOPILOT_MANAGED_REDIS_PID` to the server PID. The socket must belong to the test user under a private directory. Keep external egress denied and permit only the disposable database, Redis socket and loopback test ports. Omission of the dedicated socket skips the delivery tests.

The authenticated report POST writes the selection, job and outbox together. Test fixtures supply a simulated server-side experiment, synthetic GitHub data and a controlled HTTP adapter. The fixture diverts the unrelated enrollment sync. The dispatcher publishes the report to Redis, a Celery solo worker consumes it, and deliberate duplicate delivery checks durable effects. The preceding investigation uses fixture retrieval. Count and generation responses are synthetic. The separate loopback HTTP tests exercise socket behavior without sending fixture data to a provider.

One monotonic deadline applies to connection establishment, TLS, upload, response streaming and local acceptance. Individual I/O operations have a ten-second timeout. Late validation cannot publish a report. Closing a socket does not establish remote cancellation or a zero charge. Preserve an uncertain send without retry pending reconciliation.

## Prior controlled application results

All three cases exercised the authenticated report request, one-use simulated approval, worker execution logic, structured response checks and PostgreSQL report persistence. Each case produced one report and rejected a second use of the same approval. The insufficient-evidence case persisted an abstention. The worker received controlled provider responses through an in-process test transport. The experiment made zero commercial inference or count requests.

A nonpersistent WebKit session signed in through Next.js and FastAPI with a synthetic OAuth peer, opened the exact-function investigation from history, refreshed and reopened it. Both authenticated report reads returned HTTP 200. The standalone frontend displayed the controlled-response label, the persisted summary and the commit-pinned citation both times. A first WebKit harness attempt timed out. The successful harness restricted navigation and content to its loopback frontend. Unrelated readiness and PR-review endpoints returned 503 in this reduced fixture. A separate Redis/Celery delivery was outside the observed browser path.

The final backend run against disposable PostgreSQL passed 1,968 tests with 56 skips and two warnings. Node 24.18.0 passed all 133 frontend tests, TypeScript, ESLint and the production build. Ruff and the staged whitespace check passed. The final run includes the concurrent one-use approval test that caught a fixture-binding initialization regression during development.

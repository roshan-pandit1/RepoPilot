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

At the published uncached rate the three full token allowances cost $0.061440. Charging the cache-write multiplier to every input token brings generation to $0.067584. Proposed maximum **$0.10 total** including all fees and any token-count calls. A count requires its own authorization and disclosure review, up to one per case, with zero retries. No count is implicit in a generation approval. The exact account charges and enforceable reservation bounds are unresolved.

Record returned model, usage, reconciled charges, elapsed time, job attempts, response validation, commit and citation bindings, terminal state, report readback and browser reopening. Score uncertainty, unsupported claims and diagnostic usefulness separately from deterministic validation. The no-evidence case must return zero source hypotheses and identify missing information. Record reviewer provenance for qualitative judgments.

## Qualification boundary

The simulated executor reconstructs each request from pinned fixture bytes and current job evidence. It permits exactly one controlled adapter send per simulated authorization. Report reads derive managed execution mode from the matched durable usage reservation. A report without a usable reservation remains readable with execution mode unknown. A contradictory provider error envelope retains an uncertain reservation and yields a failed job.

Run `tests/test_managed_synthetic_reports.py`, `tests/test_experiment_executor.py`, `tests/test_provider_count_integration.py` and `tests/test_real_report_foundation.py` with the guarded disposable PostgreSQL runner. The managed fixture tests invoke the report worker function through the one-shot executor. Redis delivery and managed commercial availability require separate evidence.

Genuine execution is blocked. The legacy actual executor and count path are bound to a different fixture, and the generation send guard requires schema revision 0013. Qualify the three disclosures and the count-to-send transaction on the current 0028 schema with controlled responses before real use. Bind reviewed account pricing, count fees and exact input-token bounds to the same project and wire request. The full-window reservation alone exceeds the proposed spend cap. The adapter checks elapsed time while reading chunks and uses bounded I/O. Qualify the overall wall deadline across connection and body reads. Only after these checks pass should the operator request external count and generation approvals.

## Controlled application results

All three cases exercised the authenticated report request, one-use simulated approval, worker execution logic, structured response checks and PostgreSQL report persistence. Each case produced one report and rejected a second use of the same approval. The insufficient-evidence case persisted an abstention. The worker received controlled provider responses through an in-process test transport. The experiment made zero commercial inference or count requests.

A nonpersistent WebKit session signed in through Next.js and FastAPI with a synthetic OAuth peer, opened the exact-function investigation from history, refreshed and reopened it. Both authenticated report reads returned HTTP 200. The standalone frontend displayed the controlled-response label, the persisted summary and the commit-pinned citation both times. A first WebKit harness attempt timed out. The successful harness restricted navigation and content to its loopback frontend. Unrelated readiness and PR-review endpoints returned 503 in this reduced fixture. A separate Redis/Celery delivery was outside the observed browser path.

The final backend run against disposable PostgreSQL passed 1,968 tests with 56 skips and two warnings. Node 24.18.0 passed all 133 frontend tests, TypeScript, ESLint and the production build. Ruff and the staged whitespace check passed. The final run includes the concurrent one-use approval test that caught a fixture-binding initialization regression during development.

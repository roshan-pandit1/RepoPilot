# Groq investigation reports

The default report provider remains `mock`. Groq is an opt-in experiment on a marked disposable database. No account lookup, remote token count, inference call or charge is part of the tests. A successful controlled run cannot verify a Groq account, diagnostic quality or a free entitlement.

## What leaves the machine if separately approved

Only `exact_function` is eligible for a first live request. The controlled suite also covers `ambiguous` and `no_evidence`. The fixtures are pinned in `apps/api/evaluation/fixtures/local-report-v1`. The provider receives the system instructions, strict response schema and the screened synthetic issue and evidence package. This includes the synthetic repository name, issue number, IDs for the investigation, snapshot and evidence, commit, paths, source lines and citation. Job, tenant, approval and billing records stay local. Authentication uses a worker-only bearer header.

The first issue is “process_sync fails” with body “The named function is involved.” It has no labels or comments. The only source excerpt is the sanitized synthetic `src/tasks.py` lines 1–4 in `synthetic/report-fixture`, commit `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`. Its UTF-8 SHA-256 is `c9e558f87c10fe7e606b4f5bf49104b0c0bc481820b9c6fb5eb8acbcc173674b`. Preserve the exact request bytes including whitespace and generated identities for review. Never reuse a controlled approval or send a preview from an old job.

- The fixed [Chat Completions endpoint](https://console.groq.com/docs/api-reference) is `POST https://api.groq.com/openai/v1/chat/completions` with `openai/gpt-oss-120b`, low reasoning, `include_reasoning=false`, one choice, no streaming, no tools and `tool_choice=none`. No automatic tier selection, provider fallback, API token counting, redirect following or retries. Groq documents the chat `store` parameter as unsupported. Omit it and review the organization's actual data controls.
- [Strict outputs](https://console.groq.com/docs/structured-outputs) use the application's report schema. The converter preserves property names, including the required hypothesis title. Changed schema bytes invalidate previous reviews. Server-side validation still checks the full report, source bindings, citations and abstention. A valid citation cannot establish diagnostic correctness.
- The input ceiling is 4,096 tokens. A request byte count alone does not establish the token count including chat framing or schema overhead. Require an independently reviewed bound for the exact request before release. The completion ceiling is 1,024 tokens including reasoning. Reject usage outside these bounds. The 30-second wall clock includes the single HTTP exchange and validation. Earlier transport failure may end it sooner. A timeout cannot prove remote cancellation.
- [Free limits](https://console.groq.com/docs/rate-limits) are shared organization allowances. Verify the project, model permission, current remaining quota and an exclusively free organization with no paid conversion or fallback. Recheck if membership, key, plan or terms change. Groq's [spend limits](https://console.groq.com/docs/spend-limits) require a paid account and can lag spend by 10–15 minutes. They cannot guarantee a zero charge. A zero reservation enforces a local policy. It cannot cap the provider’s billing. If a zero maximum cannot be established, do not release.
- Review [Groq data handling](https://console.groq.com/docs/your-data). Usage metadata is retained. By default inference content can be logged for reliability or abuse monitoring for up to 30 days, longer where legally required. Record the actual organization setting for Zero Data Retention. No private source, historical data or real issues are eligible even with that setting.

## Operator review worksheet

Keep the completed worksheet private and separate from the worker grant. A key value, key digest, full billing details and unredacted screenshots must never go into an issue, chat, trace or source control. Use a redacted project alias for discussion.

| Check | Evidence needed before release | Initial status |
| --- | --- | --- |
| Project and key scope | Correct Groq organization, restricted project, scoped key and model permission | Unknown |
| Billing | Free plan, zero charge under the current terms, no paid path at quota exhaustion | Unknown |
| Limits | Project access and available request and token capacity at release | Unknown |
| Privacy | Organization data controls, retention setting and acceptance for this synthetic disclosure | Unknown |
| Input | Exact reviewed job and request digest, verified input bound including model formatting and schema | Pending |
| Execution | Separate human authorization, matching request and manifest digests, expiry and one-use private grant | Absent |

The public [rate table](https://console.groq.com/docs/rate-limits) lists 10 requests/minute, 100 requests/day, 8,000 tokens/minute and 200,000 tokens/day for this model on the free plan. The proposed per-call ceiling is 5,120 combined tokens. Public limits cannot establish available quota on an individual account. Verify the settings without a live API probe.

### Proposed one-call authorization

Only after the checks above, present the exact new held job ID, request SHA-256, review SHA-256, expiry in UTC and private offline preview alongside this request. An incomplete template conveys no authorization.

> May RepoPilot send this reviewed synthetic `exact_function` request once by HTTPS to Groq's Chat Completions endpoint with `openai/gpt-oss-120b`, low reasoning, a strict report schema, up to 4,096 verified input tokens and 1,024 completion tokens, a 30-second deadline and a total charge of $0.00? No network token counting, tools, retries, fallback, additional cases or real repository content are permitted. Stop on any failed check, provider error, invalid evidence, uncertain outcome or possible charge. Review the persisted report, usage and browser readback before any further authorization.

## Preparing a held request

Use a separate PostgreSQL database matching the existing `isolated_port` guard, on loopback with the dedicated role and database marker, and a private Redis broker. Migrate this disposable database to `0029`. The migration changes four check constraints to distinguish Groq's zero-cost ledger from existing paid-provider rules. PostgreSQL can take table locks and validate existing data. Downgrade is refused because it could invalidate persisted history. Qualification did not touch an existing database.

Use the existing synthetic GitHub and authentication fixtures. Select the provider on the server, never from browser input. On API, operator and worker set `APP_ENV=test`, `INVESTIGATION_PROVIDER=groq`, `INVESTIGATION_EXPERIMENT_ID` to the isolated experiment UUID, `INVESTIGATION_COUNT_EXTERNAL_ENABLED=false`, `INVESTIGATION_PAID_BACKGROUND_ENABLED=false`, `EMBEDDING_PROVIDER=disabled` and `EMBEDDING_ALLOW_PAID=false`. Leave local controlled execution off. Keep `INVESTIGATION_REAL_ENABLED=false` in simulated mode. Only a separately approved actual experiment uses `true`. The enabled experiment must match the caller's tenant, mode, model, zero budgets and token limits. Both concurrency and request count must equal one. Expiry cannot exceed 24 hours from the reviewed terms.

1. Authenticate, select the synthetic investigation and request a report. A held job has no outbox delivery. Repeating the request returns the same job.
2. Use `app.evaluation.experiment_executor.prepare_review(factory, ROOT, job_id=job_id, experiment_id=experiment_id, expected_status="held", groq=True)` with the repository root and the isolated session factory. Save the returned request and manifest via `write_private` outside Git. Review both exact hashes, job ID, evidence digests, disclosure, token bound, plan and privacy before requesting a new one-use authorization.
3. Keep actual execution blocked until the human has separately approved this exact request. An authorized operator and worker use `REPOPILOT_GROQ_REVIEW` pointing to the same reviewed canonical JSON file outside the checkout. The absolute regular file must be owned by the operator, mode 0600, under an owner-only 0700 directory. Do not generate placeholder proofs. The private `groq-free-grant-v1` record binds database, tenant, user, job, mode, expiry, manifest, free-only terms, zero charge, no paid fallback, disclosure, one call, zero retries and a proven input bound. See `_binding` in `apps/api/app/evaluation/groq_approval.py` for the exact keys and canonical representation. The project, terms, privacy review, input proof, human approval and worker key are identified by SHA-256. These digests bind reviewed evidence. They do not independently establish its truth.
4. Only the operator can call the internal `release_groq` function with the approved job, tenant, experiment, exact request/manifest hashes, expiry and separate grant hash. Use `simulated=False` only after actual approval. Expiry must be within 30 minutes and within both experiment and session validity. The worker cannot grant itself approval through a report request. Release atomically creates a ready approval and queues one outbox event. The worker validates the current session, access, lease, snapshot and exact disclosure again, then consumes the approval and marks the reservation sent together. A delivery with uncertain execution retains its reservation. Stop on any failure, 429, changed access, altered evidence, expiry, unexpected model, malformed output, unsupported citation, usage mismatch or billing uncertainty. Never resubmit automatically.
5. Review usage, provider, report and browser reopening before considering another experiment. An unknown execution mode is displayed as unverified. A simulated result is explicitly labeled controlled.

## Worker credential

Use a private foreground macOS terminal without recording. Start in `apps/api`. Supply the absolute path to the locked virtual environment's Python and the existing owner-only synthetic run directory outside Git. Keep the key out of shell variables, commands, grants, logs, shared configuration and chat. Enter it only at the hidden prompt. The launcher requires a foreground TTY and refuses redirected input. Never pipe a key into it.

### Offline credential binding

```zsh
/bin/zsh -f evaluation/groq-worker.zsh /absolute/venv/bin/python --bind /absolute/private/run
```

The launcher verifies the held `exact_function` preview and its time limits. A dedicated solo Celery worker with an in-memory broker reads the key with echo disabled. The worker checks the existing provider's credential format and presence at startup, then exits. Only the SHA-256 fingerprint required by the grant is written to `worker-key.sha256` (0600, outside the preview). A different key cannot replace the binding. This operation neither contacts Groq nor validates account access. It cannot release a job.

Both modes clear inherited settings, disable tracing and core dumps, suppress worker logging and use a single process. While the worker holds the key, its Python audit hook rejects child creation and exec. The worker removes the variable on exit from credential scope. Run on a trusted host with a private terminal. The launcher does not protect against a privileged process inspecting memory.

### Key rotation

Retire the previous run before binding a replacement. Confirm no send or uncertain reservation exists, stop if work is in flight, and preserve its private evidence. An operator creates an owner-only `binding-retired.json` marker on that run. The launcher refuses a marked run, including when the original approval would otherwise still be valid. This local action cannot revoke a key at Groq.

Prepare a new held fixture with new identifiers and approval. In its private run directory, `retired-keys.json` contains a nonempty JSON array of retired SHA-256 fingerprints, including earlier rotations. Pin the SHA-256 of its exact bytes in the new `preview/held.json` field `retired_keys_sha256` before freezing the preview. Never include a credential in either file. The launcher rejects missing or altered rotation records and refuses a retired key during both offline binding and grant review. Use the normal `--bind` prompt. Recheck key origin, plan, ZDR, capacity and expiry before seeking a new release. Never transfer the previous grant.

### Authorized service

Review the identity of the project the key belongs to, available quota, Free plan with no paid conversion or fallback and effective inference Zero Data Retention. Stop on any unknown. Keep the operator's reviewed records in the same 0700 run directory as `groq-grant.json`. Each file must be private, regular and bound by its exact byte digest in that grant.

- `project.json` records `key_project_confirmed` and `model_allowed` as true.
- `free_terms.json` records `free_only` and `quota_verified` as true, `paid_conversion` and `paid_fallback` as false, and `max_charge_microusd` as zero.
- `privacy_review.json` records `inference_zdr` as true. Keep supporting redacted evidence and the review time private.
- `approval.json` records the human's exact one-use decision. The grant also binds `preview/input-bound.json` and the previously bound key fingerprint. No key material goes into these records.

The one-shot operator must show the checked request bytes and account conditions first. Use `evaluation.groq_confirmation.confirm` in the foreground terminal. It clears stale input and displays only matching characters from the public approval phrase. A question mark marks a mismatch. Backspace edits and Ctrl-U clears the line. Enter exactly the displayed line and press Return. A bracketed paste previews one line, with at most one trailing line terminator. Press Return outside the paste to submit. The comparison remains case-sensitive and rejects extra whitespace, Unicode substitutions, malformed sequences and multiline input. The key prompt stays hidden. A blank line cancels. Spaces at either end, a different job suffix, EOF, interruption and timeout all stop before release. Wait for the separate hidden worker prompt before entering any credential.

The confirmation window is the lesser of eight minutes and the remaining time to the earlier of experiment and session expiry minus 125 seconds. Compare timezone-aware timestamps. After the answer, use `Review.revalidate` with a fresh authenticated held-job check and recheck the entire disclosure and private credential binding before creating a grant. A successful terminal read alone confers no permission. Stop records should contain only a fixed reason code, stage, source location and release-marker status. Never log input, credentials, fingerprints or exception text.

Only after the existing operator release, use the same Python and run paths with the prepared fixture's `private-fixture-env.json`, `pgpass`, and private Redis socket `groq.sock`. Keep ordinary dispatchers and workers off this disposable environment.

```zsh
/bin/zsh -f evaluation/groq-worker.zsh /absolute/venv/bin/python --serve /absolute/private/run
```

The launcher checks the operator release, access, pending outbox, unused approval and reviewed records before prompting. Re-enter the same key. Wait for the dedicated ready message. Only then can the separate, credential-free operator dispatch the one pending outbox record via `evaluation.groq_confirmation.dispatch_approved_report` with its publish callback targeting `generate_mock_report.apply_async(args=[job_id], task_id=job_id, queue="groq-" + job_id, retry=False)` for the reviewed ID. This helper runs the ordinary dispatcher while holding a temporary row lock on pending enrollment sync work for the same tenant and repository. The dispatcher skips locked rows and the helper rejects unrelated publishing. The sync remains pending. The worker launcher never publishes. It accepts only the report task with the matching job and Celery ID and zero retries. The existing worker lease, send-time approval, evidence, billing and validation checks still apply. The worker stops after one task or expires while idle. Stop on any error and inspect the durable ledger. Never automatically restart, redispatch, change keys or reuse approval.

## One-use draft validation and receipts

The Groq v2 disclosure adds short output instructions and uses strict JSON Schema string enums for the allowed chunk IDs, snapshot and commit. The request still carries full references. The worker checks the complete tuple, including both line numbers, against the independently verified evidence. Enum membership alone cannot establish that a citation is correct. The local validator rejects blank or oversized text, invalid shapes, unsafe claims and excessive list sizes even if the provider accepted the schema. Reconstruct and approve the new request bytes, manifest and local input bound for every new job. A previous approval cannot authorize this change.

After the worker clears its credential, it can write one private `worker-metrics.json` with the job ID, observed HTTP transport time in nanoseconds, accepted usage counts and a fixed validation category when available. A missing reasoning count remains unknown. Transport time includes network overhead. The receipt excludes provider text, validation messages and request contents. The database remains authoritative for authorization, accounting and persistence. A failed draft with known usage is still a consumed attempt. Never retry it or treat an exit code of zero as proof of publication.

## Offline regression

From `apps/api`, use the disposable PostgreSQL test runner with the private Redis socket and PID required by `tests/test_managed_synthetic_reports.py`. Deny external egress, unset actual credentials, and run `python -m pytest -q tests/test_groq_reports.py tests/test_execution_schema.py tests/test_0027_held_report_migration.py tests/test_real_report_foundation.py`. A skip of the Redis or PostgreSQL fixtures leaves the workflow unqualified. The broker test calls the dispatcher, verifies a queued task, starts a solo Celery test worker, and separately injects a duplicate delivery. No provider request leaves the process.

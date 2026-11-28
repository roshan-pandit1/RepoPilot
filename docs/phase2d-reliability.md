# Phase 2D reliability qualification

This is a synthetic, local qualification, not a production release or live GitHub acceptance. The historical archive was restored only into a new isolated database; no actual historical-user authorization or model quality was evaluated.

## Backend and parser

The full backend run at source commit `c51ece0095f0dff8c07c1702c6eaf81868839a30` recorded **1,612 passed, 42 skipped, 0 failed and 0 errors**. The skips were: 13 real-worker tests requiring disposable integration opt-in, 13 macOS sandbox tests requiring isolated opt-in, 8 unconfigured P191 PostgreSQL targets, 3 isolated synthetic-execution opt-ins, 2 unavailable reviewed parser-broker cases, 2 optional inference-dependency cases and 1 absent trusted host report. The subsequent documentation-only update does not change the tested code. The preceding run recorded 1,609 passed and 39 skipped.

The earlier runs failed: 1,401 passed / 51 failed / 138 errors / 38 skipped with incorrectly shaped guarded PostgreSQL targets; 1,590 passed / 8 failed / 37 skipped before test-environment and code corrections; 1,598 passed / 1 failed / 37 skipped with an incorrect stale-state reason in a revised assertion; 1,593 passed / 1 failed / 7 errors / 37 skipped with a Git ownership mismatch; and 1,600 passed / 1 failed / 38 skipped when a CIE child did not signal readiness within the test's 1.5-second startup window. These failures are retained in the local qualification evidence. A Git ownership probe reproduced the mount mismatch; the test now uses a private, test-user-owned source copy without disabling Git's ownership checks. The CIE test now gives its *test-only* child-start handshake more time and still verifies timeout and reaping; a separate assertion keeps the production two-second ceiling unchanged. The exact cause of the observed slow startup was not established.

A synthetic Go parser workload reproduced a native crash when Tree-sitter 0.25.2's read and progress callbacks were combined on Linux/arm64. The implementation now parses bounded bytes using that pinned version's native timeout instead of combining callbacks. Focused Linux tests passed, including the large Go input and an enforced deadline; both Go tests also passed on macOS using local wheels verified against the lockfile. The timeout property is deprecated upstream; updating Tree-sitter requires renewed deadline and crash qualification. This is not a claim of complete parser isolation.

`apps/api/Dockerfile.test` installs Git and locked Python dependencies separately from the production image, plus the locked, hash-checked NumPy package used by a non-inference test. `evaluation.phase2d_targets` rejects unmarked or nonempty targets before fixtures may mutate them. The opt-in suite runner uses three new, separately marked databases on an internal-only Docker network and a disk-backed dedicated volume. PostgreSQL trust authentication is confined to that test network and is not a production configuration. It retains the test volume and private logs rather than deleting them.

To reproduce after committing the desired source, build the test image and provide the retained developer-authored synthetic demo evidence and a private artifact directory outside the checkout:

```sh
docker build -f apps/api/Dockerfile.test -t repopilot-api-test:phase2d apps/api
python3 apps/api/evaluation/run_phase2d_suite.py \
  --image repopilot-api-test:phase2d \
  --trusted-demo /path/to/synthetic-demo-results.json \
  --artifact-parent /path/to/private-artifacts
```

The runner requires local Docker Desktop, a clean checkout, and sufficient free disk. It creates uniquely named resources, logs the exact commit, and returns pytest's exit code. Base image tags and Debian package versions are not fully pinned; byte-for-byte build reproducibility is not established.

## Historical data and full-stack paths

The retained historical dump's checksum was checked before restoring a new database. The copy upgraded from 0014 to 0023 and passed Alembic drift checking. Counts and baseline-column hashes matched for 36 tables; both historical investigations retained their 20 evidence rows, matching fingerprints and manifest digests. No worker or API was started against the restored historical database. Historical-user authentication and live GitHub remain unverified.

A new marker-verified synthetic investigation stack exercised browser OAuth, repository enrollment and indexing, snapshot publication, one investigation, its mock report, and lost-response keyed replay plus intentional reinvestigation. PostgreSQL recorded one completed indexing job, one published snapshot, three completed investigations and manifests, three processed investigation outboxes, one report and one processed report outbox. The fixture source fingerprint, evidence digest and report citation were recomputed. A separate nonpersistent WebKit session saw unauthenticated 401 and cross-tenant 404 for the job, evidence, report and CIE endpoints. The first tenant-browser attempt failed before recording a useful diagnostic; the instrumented rerun passed. Browser logs also recorded an expected 503 for the disabled PR endpoint, an initial report 404 and aborted fetches. Copy-button activation was observed, but actual clipboard contents were not verified.

The original synthetic PR harness passed through disposable PostgreSQL, Redis, dispatcher, Celery and WebKit; its review completed with partial coverage, useful feedback survived refresh, and the second tenant was denied. The harness now installs frontend dependencies from the lockfile in its disposable copy rather than symlinking another checkout's dependencies. Its retained test credentials and screenshots are synthetic and remain in a private artifact directory when retention is requested.

A clean Node 22 `npm ci`, frontend build, 124 frontend tests, TypeScript and ESLint passed. The actual standalone image served the homepage and a static JavaScript asset, and forwarded health, authentication and PR requests to a synthetic backend. This is an isolated packaging/proxy smoke test, not integrated production deployment or full browser proof of every route.

## Recovery and release boundaries

- A real Celery worker was killed before persistence; after the actual 240-second lease elapsed naturally, the dispatcher-driven recovery test completed one durable investigation. A separate two-worker race retained the accepted result after the stale worker resumed. The dispatcher invokes the production loop with a test-specific queue router. These tests did not manually advance the lease, but do not prove automatic redelivery of the original broker message.
- A dispatcher was killed before delivery and restarted. A separate checkpoint killed the production dispatcher loop after broker publication and before the delivery transaction committed; the restarted process recovered the accepted work without duplicate durable investigations. The first scenario does not establish behavior after acquiring a row lock.
- The isolated dispatcher-before-delivery and post-publication checks each passed once; the natural-expiry and stale-worker checks each passed once in approximately 257 seconds. Those four runs used the macOS process network restriction and separate disposable PostgreSQL and Redis instances.
- Controlled Redis and PostgreSQL outages and an API restart were exercised with disposable services. The PostgreSQL outage test did not establish whether delivery happened before the outage. An interrupted indexing worker recovered after natural lease expiry without publishing its incomplete snapshot. A concurrent reindex and investigation retained the original investigation's snapshot binding and evidence after the new snapshot was published.
- The recovery tests use synthetic data. Earlier native recovery runs unintentionally sent 85 GET requests to GitHub, all observed responses being 401 with a synthetic fixture token; no GitHub writes were observed. Log inspection cannot prove that no unlogged requests occurred. The test routing was corrected to prevent unrelated tasks from being consumed, child environments were restricted, and subsequent macOS runs were restricted at the OS network boundary to their disposable PostgreSQL and Redis ports. A local-port canary verified this rule for the tested process. This is network confinement for those processes, not a complete filesystem, process, or resource sandbox.
- Automatic broker redelivery after acknowledgement loss remains unverified. Earlier checks that manually replayed messages or advanced test timestamps are not evidence of natural redelivery or lease recovery.

No request-key mapping expiration, outbox retention policy, quotas, operational alerts, persistent-log policy, encrypted off-host backup, key-management procedure or disaster-recovery objective was implemented. The prior operational-security assessment remains applicable. **Phase 2D remains PARTIAL and MVP release NO_GO until the missing recovery and production controls are qualified.**

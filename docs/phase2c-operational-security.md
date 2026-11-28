# Phase 2C operational security assessment

This assessment distinguishes observed controls from proposed operational policy. It is not a production security certification.

## Backup confidentiality and consistency

The retained Phase 2B PostgreSQL archive was observed with owner-only file permissions (`0600`) in an owner-only directory (`0700`). Its volume resolves to the macOS data volume; `diskutil info` reported FileVault enabled for that volume. FileVault provides volume-at-rest protection, but the archive itself is not separately encrypted and is readable by its owner and compromised processes while the volume is unlocked. No encrypted off-host copy, managed encryption key, backup retention policy, or disaster-recovery objective was verified. The archive was not modified or copied for this assessment.

The Phase 2B archive is a transactionally consistent PostgreSQL snapshot, not a coordinated snapshot of PostgreSQL plus Redis or of all in-flight application work. A restore drill must isolate networking, neutralize restored authentication and secrets in a derived copy, disable dispatchers and workers, and explicitly reconcile pending work before enabling any processing. Do not infer that restoring Redis and PostgreSQL from separate times recovers exactly-once delivery or quiescence.

Proposed release prerequisites: select an owner-controlled, separately encrypted backup mechanism with managed recipient keys and recovery ownership; define access, retention and deletion policies; verify checksums and independent isolated restores at a documented cadence; test restoration and queue reconciliation; obtain authorization before any off-host transfer. Do not embed passwords or keys in scripts, logs, Git, images or backups. Preserve the original backup until an authorized retention policy says otherwise.

## Source and build exclusions

Before this branch, the API Docker context excluded `.env` but not all `.env.*` variants or general backup and private-key suffixes; the web context excluded `.env.*` but not general backups or private keys. The historical archive is outside those contexts, so this observation is an exposure risk rather than evidence it entered an image. This branch adds common key and database-archive suffixes to the Git and both Docker ignore files, and adds nested `.env` exclusions to the Docker contexts. Scratch-only Docker builds using synthetic root and nested canaries verified these specific patterns; other filenames remain possible. Before building, inspect the exact context and explicitly exclude configuration secrets, database archives, keys, browser profiles and private verification artifacts. Docker ignore patterns and Git ignore patterns reduce accidents; they cannot prove that a build context or a commit contains no secret, and force-add or alternate filenames can bypass them. Review context contents, staged files and image layers using tools that do not print secrets.

## Retention, quotas and logs

The durable investigation request mapping is defined in `apps/api/app/domain/models.py` as a tenant/user/request-key primary key with a foreign key to its owning job. The model includes creation time but no expiry field. The inspected investigation creation path did not establish a per-tenant request-mapping quota or retention policy. Do not add silent expiry: define and communicate the replay guarantee, deletion behavior, tenant-level quotas and error behavior before implementing any lifecycle change. Add abuse controls with concurrency tests that preserve authorization, intentional reinvestigation and atomic outbox behavior.

The investigation and report dispatch loops in `apps/api/app/workers/dispatcher.py` use retry delays capped at 300 seconds; the inspected loops have no attempt ceiling. This is source inspection, not proof that recovery fails. Define a monitored operational contract for prolonged broker outages, alerting, backlog capacity, retry/terminal behavior and manual recovery before changing delivery guarantees. Establish explicit outbox retention and cleanup only after verifying replay, audit and referential-integrity requirements.

The indexing lifecycle logger (`apps/api/app/core/index_logging.py`) emits event and identifier fields rather than source contents in that function. This is not an audit of every log sink, exception, access log or third-party library. Before production, verify redaction across those paths, define log access and retention, and avoid recording source, session tokens or secrets. Review source-data deletion and backups together; deleting a live record alone does not remove retained backup copies.

## Operational boundaries

Real-provider execution remains outside this qualification. Database migration success on an isolated restore does not establish live-user authorization, full application security, reproducible production recovery, or a commercially acceptable recovery time. Record incident ownership and monitor storage, database connections, outbox age, queue backlog, worker leases and failed jobs without exporting source code. Test worker and dispatcher failures against disposable environments before defining release guarantees.

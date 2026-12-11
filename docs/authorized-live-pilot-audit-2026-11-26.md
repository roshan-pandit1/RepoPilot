# Authorized live pilot: incremental audit, 2026-11-26

This is a partial run record, not a completed security assessment. No existing
service or database was inspected or modified. The working tree was clean at
the start of this audit. Acceptance criteria: a live review requires a verified
installation, a public authorized repository, pinned identities, persisted
worker results and an authenticated browser; independent claims require an
independent reviewer. No such live review or independent review was performed.

## GitHub connection and safety

[BLOCKED] The process environment contains no configured GitHub App ID, App
signing key, OAuth client ID or secret, or installation-auth enable flag. Only
presence was checked; no credential values or unrelated stores were inspected.
This does not prove that the user's other local configurations lack an App. No
installation identity, repository visibility, owner authorization, or suitable
Daytona PR was verified in this run. The live pilot is blocked pending an
explicitly configured and verified installation. No GitHub write or model
inference was initiated in this audit.

[MOCKED-GITHUB] Source inspection found personal-account installation verification
against the authenticated GitHub user's stable ID, selected public repositories,
repository IDs, and required read permissions in `apps/api/app/modules/github/
enrollment.py`. Its behavior was exercised by local auth and PR-review test
selections, not a live GitHub installation. Existing organization and private
repository enrollment are excluded by this contract. Authentication uses a
one-use OAuth attempt with an expiring cookie and PKCE in `auth/routes.py`.

[MOCKED-GITHUB] Focused test selection 1 (GitHub clients, installation token,
PR API, parser, scanner, reviewer responses): 80 passed, 13 skipped, 0 failed.
Selection 2 (auth enrollment, PR core, source client, quality): 68 passed,
1 skipped, 0 failed. A repeated auth/client/token selection passed 30 and
skipped 1; it overlaps those selections and must not be added to their counts.
The disabled pytest cache plugin produced an unknown `cache_dir` warning.

[MOCKED-GITHUB] Security control assessment: forged installation IDs, OAuth
state and tenant checks: TESTED by local tests, no independent assessment;
permission downgrades and stale publication: TESTED in synthetic PR tests;
scoped token expiration: TESTED against mock responses; cross-process revocation
race: ASSUMED, not demonstrated atomic. Source inspection found fixed GitHub
origins and signature comparison plus delivery tracking, but SSRF, webhook
replay, log redaction, queue poisoning, oversized reviews and supply-chain
controls were not exhaustively reassessed here: ASSUMED. Prompt-injection
resistance has not been independently tested in this run: ASSUMED. These are
not production security certifications.

## Parser boundaries

[SYNTHETIC-FIXTURE] The TypeScript child uses a checked Node/compiler hash,
parse-only runner, source and output byte limits, a timeout, process-group
termination and a minimal environment. It refuses production configuration.
The Node heap limit is not a hard full-process memory cap: RSS is sampled.
Its macOS profile is deny rules layered on allow-default, not complete OS
filesystem confinement. Network, filesystem and process canaries do not prove
full containment. Thirteen optional tests were initially skipped in the default
baseline. With explicit opt-in, execution under the outer tool sandbox failed:
10 failed, 13 passed. A rerun outside that outer sandbox, preserving the
application's own sandbox, passed 23, failed 0, skipped 0. This distinguishes
the observed outer-sandbox interference; it is not proof of production safety.
The Python supervised parser child applies CPU, open-file, core and file-size
rlimits; a hard address-space cap and concurrency exhaustion were not verified.
No new parser resource limits were introduced without platform validation.

## Evaluation and telemetry

[DEVELOPER-LABELED] The prior packet has 16 original snippets and four public
references; redistribution rights and contextual excerpts remain unresolved.
Treat it as NOT SHAREABLE pending owner/license review. The reconciliation code
supports pending, disagreement, adjudication and frozen ground truth; reviewer
identity and independence cannot be established automatically. This run did
not collect reviewers or audit every requested metric. INDEPENDENT REVIEWERS: 0.
INDEPENDENT ACCURACY: NOT MEASURED.

[DEVELOPER-LABELED] PR-detail aggregate fields expose terminal duration, file
counts and current-user feedback counts; finding opens, patch opens, queue wait,
parser time, token counts and measured cost were not verified. Cost and user
usefulness are NOT MEASURED. No inference cost was inferred.

## Other checks and limitations

[SYNTHETIC-FIXTURE] Ingestion, inference guard, ledger, offline-fixture and
supervised-parser selection: 126 passed, 1 skipped, 0 failed. Some selections
use in-process SQLite and are not PostgreSQL row-lock evidence.
[DEVELOPER-LABELED] Frontend tests: 121 passed, 0 failed, 0 skipped; ESLint
passed. TypeScript compiler passed with incremental output disabled; the normal
command failed because the filesystem sandbox denied its cache write. Ruff
passed with caching disabled after the normal cache write was similarly denied.
`git diff --check` passed before this record was created.
[BLOCKED] No new PostgreSQL migration/drift, Redis/Celery, real browser, offline lock
verification or real-developer evaluation was run in this incremental audit.
Prior results are historical, not this run's evidence. [DEVELOPER-LABELED] A
Node 24 production build passed in a disposable copy using symlinked existing
dependencies; 27 standalone tracing warnings were emitted. The standalone server
returned HTTP 200 in the same environment, but its parent dependency symlink
means self-contained packaging remains unverified. An initial smoke attempt was
blocked by sandbox loopback restrictions; the isolated loopback rerun succeeded.
A setup error copied .env.local into the temporary build and Next.js began loading
it; the build was stopped and the copied file removed without inspecting or
printing it. The successful build was run after that removal. No claim is made
about the contents of the file. The temporary copy was removed after testing.

## Gates and next action

| Gate | Status | Reason |
| --- | --- | --- |
| G1 live GitHub review | BLOCKED | [BLOCKED] No verified authorized installation. |
| G2 independent security | BLOCKED | [BLOCKED] No independent security review. |
| G3 independent quality | NOT MEASURED | [HUMAN-LABELED] Zero independent reviewers. |
| G4 production privacy/isolation | PARTIAL | [SYNTHETIC-FIXTURE] Parser controls tested; confinement incomplete. |
| G5 deployment/operations | BLOCKED | [BLOCKED] Current-run packaging and infrastructure tests incomplete. |
| G6 review cost/latency | NOT MEASURED | [BLOCKED] No live review. |
| G7 usefulness/demand | NOT MEASURED | [BLOCKED] No real user study. |

[BLOCKED] The user can register and install their own App on one public personal
repository they control, with Metadata, Contents and Pull requests read-only,
and configure the app server-side without sharing secrets in chat. Use the
exact configured OAuth callback; a webhook needs an approved reachable HTTPS
endpoint and a protected high-entropy secret. Do not use a tunnel without
separate authorization. Verify visibility, repository selection, installation
ownership, and a suitable PR before running a review. See GitHub's official
[registration](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app)
and [webhook](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/using-webhooks-with-github-apps)
documentation. Remaining priorities are independent security review, live
installation verification, evaluator rights and independent labels, production
isolation and operations, and a real user study. No willingness to pay or
commercial superiority is established.

# Phase 1 preflight evidence — 2026-11-26 15:58 UTC

- `git status --short --branch`: `## main...origin/main`, untracked `docs/authorized-live-pilot-audit-2026-11-26.md`.
- HEAD: `d5f87bc9f161dcd2ba2c8d688eb0fc628bb162e2`.
- Read-only process-name filter for Docker, uvicorn, Celery, Redis, PostgreSQL, Next server and RepoPilot: no matches.
- Read-only listener enumeration showed no listeners on 3000, 8000, 5432 or 6379 and no identifiable application listener. Other unrelated listeners were present.
- Docker CLI was not found in PATH or the standard checked installation paths; no Docker operation was performed.
- Source migration head file identifies revision `0022`, parent `0021`. Runtime database revision: not observed.
- Historical investigation `213efc43-176c-478d-ab46-84ec187060f8`, repository `roshan-pandit1/RepoPilot`, commit `1d26667b64527b41e67013bd00d326ab86ada8de` are prior documentation only, not verified in this run.
- No application URL, running application version, compatible database, authorized session, live investigation or before/after job counts could be established.
- No application requests, browser sessions, screenshots, clipboard reads, migrations or service changes were made. No tests were run.
- Code inspection: CIE GET performs GitHub issue/access reads, takes database read locks and spawns bounded analysis; it does not enqueue a job or invoke a model (`apps/api/app/modules/investigation/routes.py:492`). History polls after 30 seconds (`apps/web/components/investigation-workspace.tsx:245`). Submit and report buttons are mutations and were not used (`apps/web/components/investigation-workspace.tsx:327`).

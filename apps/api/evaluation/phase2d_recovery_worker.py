"""Guarded synthetic GitHub adapter for the production investigation task."""

import os

from evaluation.p2c_recovery_guard import guard

guard()

from app.workers import tasks  # noqa: E402
from evaluation.p2c_recovery_worker import github, pause  # noqa: E402

_process = tasks.process_investigation


def _synthetic_investigation(job_id):
    return _process(job_id, github=github,
                    work=pause if os.environ.get("RECOVERY_MODE") == "before" else None)


# The real Celery task and dispatcher remain in use; only the external GitHub
# client and the controlled pre-persistence checkpoint are test substitutes.
tasks.process_investigation = _synthetic_investigation
celery = tasks.celery

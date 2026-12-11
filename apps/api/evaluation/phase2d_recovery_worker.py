"""Guarded synthetic GitHub adapter for the production investigation task."""

import os
from pathlib import Path
import time

from evaluation.p2c_recovery_guard import guard

guard()

from evaluation.phase2d_network_guard import activate  # noqa: E402
activate()

from app.workers import tasks  # noqa: E402
from evaluation.p2c_recovery_worker import github, pause  # noqa: E402

_process = tasks.process_investigation


def _pause_until_released():
    Path(os.environ['RECOVERY_SIGNAL']).touch(mode=0o600)
    release = Path(os.environ['RECOVERY_RELEASE'])
    deadline = time.monotonic() + 360
    while time.monotonic() < deadline:
        if release.exists():
            return
        time.sleep(.1)
    raise TimeoutError('synthetic_recovery_checkpoint_timeout')


def _synthetic_investigation(job_id):
    mode = os.environ.get("RECOVERY_MODE")
    work = pause if mode == "before" else _pause_until_released if mode == "stale" else None
    return _process(job_id, github=github, work=work)


# The real Celery task and dispatcher remain in use; only the external GitHub
# client and the controlled pre-persistence checkpoint are test substitutes.
tasks.process_investigation = _synthetic_investigation
celery = tasks.celery

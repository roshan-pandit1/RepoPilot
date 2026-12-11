"""Synthetic-only pause point for testing interrupted indexing."""

import os
import re
import time

from evaluation.phase1f_bootstrap import celery  # noqa: F401
from app.modules.github import source_client
from redis import Redis

if not (re.fullmatch(r'repopilot-p2d-fs-[a-f0-9]{16}', os.environ.get('RP_PHASE1F_PROJECT', ''))
        and os.environ.get('RP_PHASE2D_PAUSE_INDEX') == '1'):
    raise RuntimeError('phase2d_index_worker_environment_rejected')

_blob = source_client.GitHubSourceClient.blob


def _pause_before_blob(self, *args, **kwargs):
    broker = Redis.from_url(os.environ['REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)
    try:
        broker.set('phase2d:index-paused', '1', ex=600)
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            if broker.get('phase2d:index-release') == b'1':
                return _blob(self, *args, **kwargs)
            time.sleep(.1)
        raise TimeoutError('synthetic_index_checkpoint_timeout')
    finally:
        broker.close()


source_client.GitHubSourceClient.blob = _pause_before_blob

"""Pause the real dispatcher loop after publishing a synthetic task."""

import os
from pathlib import Path
import time

from evaluation.p2c_recovery_guard import guard

guard()

from evaluation.phase2d_network_guard import activate  # noqa: E402
activate()

from app.workers import dispatcher  # noqa: E402

_publish = dispatcher.investigate_issue.apply_async
_mode = os.environ.get('RECOVERY_DISPATCH_MODE')
if _mode not in {'checkpoint', 'normal'}:
    raise RuntimeError('phase2d_dispatcher_mode_rejected')


def _publish_then_pause(*args, **kwargs):
    # Only investigation tasks go to the dedicated worker queue. Unrelated
    # synthetic setup events remain unconsumed on the broker's default queue.
    kwargs['queue'] = os.environ['P17_QUEUE']
    result = _publish(*args, **kwargs)
    if _mode == 'checkpoint':
        Path(os.environ['RECOVERY_SIGNAL']).touch(mode=0o600)
        while True:
            time.sleep(1)
    return result


dispatcher.investigate_issue.apply_async = _publish_then_pause

if __name__ == '__main__':
    dispatcher.main()

"""Fixed, no-inference cgroup probes for the private minimal Linux guest."""
import json
from pathlib import Path
import signal
import subprocess
import time

from guest_cgroup import ServiceTree, initialize

ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C'}
MIB = 1024 ** 2


def emit(name, result):
    print('RP_RESULT ' + json.dumps({'check': name, **result}, sort_keys=True), flush=True)


def probe(name, code, deadline, limits, observe):
    tree = ServiceTree(name, **limits)
    try:
        tree.start(['/usr/bin/python3', '-I', '-c', code], env=ENV, timeout=deadline,
                   output=subprocess.DEVNULL)
        observed = observe(tree)
    finally:
        final = tree.close()
    if final['populated'] or final['tasks']:
        raise RuntimeError('service tree remained populated')
    emit(name, {'limits': limits, 'observed': observed, 'final': final})


def wait(tree, predicate, timeout=5):
    stop = time.monotonic() + timeout
    while time.monotonic() < stop:
        value = tree.stats()
        if predicate(value):
            return value
        time.sleep(.025)
    raise RuntimeError('expected kernel counter missing')


def check_cgroups():
    initialize()
    base = dict(memory=64 * MIB, tasks=8, quota=25000)

    def descendants(tree):
        sample = wait(tree, lambda v: v['tasks'] == 2 and v['memory_current'] >= 32 * MIB
                      and v['cpu']['nr_throttled'] >= 1)
        members = (tree.group / 'cgroup.procs').read_text().split()
        for pid in members:
            status = Path('/proc', pid, 'status').read_text()
            if 'Uid:\t65534\t65534\t65534\t65534' not in status or 'NoNewPrivs:\t1' not in status:
                raise RuntimeError('service privileges unexpected')
        if len(members) != 2:
            raise RuntimeError('parent and child required')
        try:
            while True:
                tree.check()
                time.sleep(.025)
        except TimeoutError:
            return {'members': len(members), 'sample': sample, 'deadline_seconds': 2}

    probe('accounting', """import os
pid=os.fork()
if not pid: os.setsid()
allocation=bytearray(20*1024**2)
while True: pass
""", 2, base, descendants)

    def oom(tree):
        value = wait(tree, lambda v: v['memory_events']['oom_kill'] > 0 and not v['populated'])
        if tree.proc.wait(timeout=2) != -signal.SIGKILL:
            raise RuntimeError('group OOM did not kill service leader')
        return value

    probe('memorylimit', """import os,time
if os.fork(): time.sleep(10)
else: allocation=bytearray(96*1024**2)
""", 8, dict(base, memory=48 * MIB), oom)

    def pid_limit(tree):
        value = wait(tree, lambda v: v['tasks'] == 4 and v['pids_events']['max'] > 0)
        try:
            tree.check()
        except RuntimeError as exc:
            if str(exc) == 'service resource violation':
                return value
            raise
        raise RuntimeError('task violation not detected')

    probe('tasklimit', """import os,time,threading
if os.fork()==0: time.sleep(10)
else:
    try:
        for _ in range(5): threading.Thread(target=time.sleep,args=(10,)).start()
    except RuntimeError: pass
    time.sleep(10)
""", 8, dict(base, tasks=4), pid_limit)


if __name__ == '__main__':
    check_cgroups()

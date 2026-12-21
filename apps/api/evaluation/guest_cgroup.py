"""Supervise a service tree in a fresh cgroup on the dedicated offline Linux guest."""
import ctypes
import os
from pathlib import Path
import subprocess
import time


ROOT = Path('/sys/fs/cgroup')


def fields(path):
    return {k: int(v) for k, v in (line.split() for line in path.read_text().splitlines())}


def initialize():
    if (os.geteuid() != 0 or 'repopilot.qualification=1' not in Path('/proc/cmdline').read_text().split()
            or '/sys/fs/cgroup cgroup2 ' not in Path('/proc/mounts').read_text()
            or not {'memory', 'pids', 'cpu'} <= set((ROOT / 'cgroup.controllers').read_text().split())):
        raise RuntimeError('dedicated cgroup v2 guest required')
    (ROOT / 'cgroup.subtree_control').write_text('+cpu +memory +pids')
    # Adopt orphaned service grandchildren so that they can be reaped after group kill.
    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError('cannot become subreaper')


class ServiceTree:
    """Single-threaded guest supervisor. No untrusted code runs before enlistment and UID drop."""

    def __init__(self, name, *, memory, tasks, quota):
        self.group = ROOT / name
        if (not name.isascii() or not name.isalnum() or not 16 << 20 <= memory <= 8 << 30
                or not 2 <= tasks <= 256 or not 1000 <= quota <= 400000):
            raise ValueError('invalid service limits')
        self.group.mkdir()
        self.proc = None
        try:
            for key, value in [('memory.max', memory), ('memory.swap.max', 0), ('memory.oom.group', 1),
                               ('pids.max', tasks), ('cpu.max', f'{quota} 100000')]:
                control = self.group / key
                control.write_text(str(value))
                if control.read_text().strip() != str(value):
                    raise RuntimeError('limit readback failed: ' + key)
            self.stats()
        except BaseException:
            self.group.rmdir()
            raise

    def start(self, argv, *, env, timeout, output=None, pass_fds=(), uid=65534):
        if self.proc is not None or not 0 < timeout <= 120 or uid not in (65533, 65534):
            raise ValueError('invalid service start')
        self.deadline = time.monotonic() + timeout

        def enlist():
            # This guest program is single-threaded. Membership is inherited across fork and exec.
            (self.group / 'cgroup.procs').write_text(str(os.getpid()))

        self.proc = subprocess.Popen(
            ['/usr/bin/setpriv', f'--reuid={uid}', f'--regid={uid}', '--clear-groups', '--no-new-privs',
             '--bounding-set=-all', '--inh-caps=-all', '--ambient-caps=-all', '--', *argv],
            env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=output, preexec_fn=enlist,
            start_new_session=True, close_fds=True, pass_fds=pass_fds,
        )

    def check(self):
        if time.monotonic() >= self.deadline:
            raise TimeoutError('service deadline')
        if self.proc.poll() is not None:
            raise RuntimeError('service exited')
        if fields(self.group / 'pids.events')['max'] or fields(self.group / 'memory.events')['oom']:
            raise RuntimeError('service resource violation')

    def stats(self):
        return {
            'memory_peak': int((self.group / 'memory.peak').read_text()),
            'memory_current': int((self.group / 'memory.current').read_text()),
            'memory_events': fields(self.group / 'memory.events'),
            'tasks': int((self.group / 'pids.current').read_text()),
            'pids_events': fields(self.group / 'pids.events'),
            'cpu': fields(self.group / 'cpu.stat'),
            'populated': fields(self.group / 'cgroup.events')['populated'],
        }

    def close(self):
        # cgroup.kill covers concurrent forks and descendants that start a new process session.
        (self.group / 'cgroup.kill').write_text('1')
        if self.proc is not None:
            self.proc.wait(timeout=3)
        deadline = time.monotonic() + 3
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                if not fields(self.group / 'cgroup.events')['populated']:
                    break
            else:
                if pid:
                    continue
            if time.monotonic() >= deadline:
                raise RuntimeError('tree cleanup incomplete')
            time.sleep(.02)
        result = self.stats()
        self.group.rmdir()
        return result

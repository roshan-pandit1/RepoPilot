"""Fixed synthetic macOS isolation canary; never launches Ollama or reads source.

The profile is process-scoped, and the canary observes only its own sockets.
This is preparation evidence, not an Ollama execution or a hardened sandbox.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import errno
import json
import os
from pathlib import Path
import selectors
import signal
import socket
import subprocess
import sys
import tempfile
import time

SANDBOX = Path('/usr/bin/sandbox-exec')
PS = Path('/bin/ps')
MAX_WALL_SECONDS = 8.0
MAX_SAMPLED_RSS_KIB = 8 * 1024 * 1024

# Application-owned program only: it never imports or executes reviewed source.
# Arguments are loopback ports supplied by the local parent, not user commands.
_CANARY = r'''import json, os, socket, sys
listen_port, blocked_port, forbidden_bind = map(int, sys.argv[1:])
def attempt_connect(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(('127.0.0.1', port))
def attempt_bind(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(('127.0.0.1', port))
            return 0
        except OSError as exc:
            return exc.errno
blocked_connect = attempt_connect(blocked_port)
blocked_bind = attempt_bind(forbidden_bind)
try:
    child = os.fork()
except OSError as exc:
    blocked_fork = exc.errno
else:
    if child == 0:
        os._exit(0)
    os.waitpid(child, 0)
    blocked_fork = 0
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
    server.settimeout(4.0)
    server.bind(('127.0.0.1', listen_port))
    server.listen(1)
    print(json.dumps({'pid': os.getpid(), 'blocked_connect': blocked_connect,
                      'blocked_bind': blocked_bind, 'blocked_fork': blocked_fork}), flush=True)
    conn, _ = server.accept()
    with conn:
        conn.settimeout(1.0)
        assert conn.recv(16) == b'canary'
        conn.sendall(b'ok')
'''


@dataclass(frozen=True)
class ProbeResult:
    allowed_loopback_listener: bool
    other_loopback_connect_errno: int
    other_loopback_bind_errno: int
    child_fork_errno: int
    sampled_rss_kib: int
    wall_seconds: float
    child_exit: int


def sandbox_profile(port: int) -> str:
    if type(port) is not int or not 1025 <= port <= 65535:
        raise ValueError('invalid_canary_port')
    # A future metadata-only daemon may bind just this loopback port; it is
    # not allowed any outbound socket. Loopback listener access is unauthenticated.
    return ('(version 1)(allow default)(deny network-outbound)(deny network-bind)(deny process-fork)'
            f'(allow network-bind (local ip "localhost:{port}"))')


def validate_result(result: ProbeResult) -> None:
    if (result.allowed_loopback_listener is not True or type(result.child_exit) is not int or result.child_exit != 0
            or type(result.other_loopback_connect_errno) is not int
            or type(result.other_loopback_bind_errno) is not int
            or type(result.child_fork_errno) is not int
            or result.other_loopback_connect_errno not in (errno.EPERM, errno.EACCES)
            or result.other_loopback_bind_errno not in (errno.EPERM, errno.EACCES)
            or result.child_fork_errno not in (errno.EPERM, errno.EACCES)
            or type(result.sampled_rss_kib) is not int or result.sampled_rss_kib <= 0
            or type(result.wall_seconds) not in (int, float)
            or not 0 < result.wall_seconds <= MAX_WALL_SECONDS):
        raise RuntimeError('canary_failed_closed')


def _sample_rss(pid: int) -> int:
    result = subprocess.run([str(PS), '-o', 'rss=', '-p', str(pid)], check=False,
                            capture_output=True, text=True, timeout=1,
                            env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
    value = result.stdout.strip()
    if result.returncode or not value.isascii() or not value.isdecimal():
        raise RuntimeError('rss_monitor_unavailable')
    return int(value)


def _check_canary_rss(pid: int) -> int:
    """Check one sample; the caller terminates the owned process group on failure."""
    value = _sample_rss(pid)
    if value > MAX_SAMPLED_RSS_KIB:
        raise RuntimeError('sampled_rss_limit_exceeded')
    return value


def run_probe() -> ProbeResult:
    """Run the fixed canary in a fresh process group, or fail closed."""
    if sys.platform != 'darwin' or not SANDBOX.is_file() or not PS.is_file():
        raise RuntimeError('macos_sandbox_unavailable')
    started = time.monotonic()
    proc = None
    with tempfile.TemporaryDirectory(prefix='repopilot-4a3-canary-') as directory:
        # The child cannot inherit credentials or user-controlled runtime options.
        env = {'PATH': '/usr/bin:/bin', 'HOME': directory, 'TMPDIR': directory,
               'LANG': 'C', 'LC_ALL': 'C', 'PYTHONDONTWRITEBYTECODE': '1'}
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocked:
            blocked.bind(('127.0.0.1', 0))
            blocked.listen(1)
            blocked_port = blocked.getsockname()[1]
            # Reserve and immediately release two candidate ports. A collision
            # is a fail-closed probe failure, not permission to inspect another service.
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserve:
                reserve.bind(('127.0.0.1', 0))
                listen_port = reserve.getsockname()[1]
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserve:
                reserve.bind(('127.0.0.1', 0))
                forbidden_port = reserve.getsockname()[1]
            if len({blocked_port, listen_port, forbidden_port}) != 3:
                raise RuntimeError('canary_port_collision')
            argv = [str(SANDBOX), '-p', sandbox_profile(listen_port), sys.executable, '-I', '-c', _CANARY,
                    str(listen_port), str(blocked_port), str(forbidden_port)]
            try:
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, env=env, start_new_session=True)
                assert proc.stdout is not None
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    if not selector.select(timeout=3.0):
                        raise RuntimeError('canary_start_timeout')
                line = proc.stdout.readline(2049)
                if len(line) > 2048 or not line.endswith(b'\n'):
                    raise RuntimeError('invalid_canary_output')
                value = json.loads(line)
                if (not isinstance(value, dict) or set(value) != {'pid', 'blocked_connect', 'blocked_bind', 'blocked_fork'}
                        or value['pid'] != proc.pid
                        or type(value['blocked_connect']) is not int or type(value['blocked_bind']) is not int
                        or type(value['blocked_fork']) is not int):
                    raise RuntimeError('invalid_canary_output')
                rss = _check_canary_rss(proc.pid)
                with socket.create_connection(('127.0.0.1', listen_port), timeout=1) as client:
                    client.sendall(b'canary')
                    allowed = client.recv(2) == b'ok'
                remaining = max(0.1, MAX_WALL_SECONDS - (time.monotonic() - started))
                code = proc.wait(timeout=remaining)
                result = ProbeResult(allowed, value['blocked_connect'], value['blocked_bind'], value['blocked_fork'],
                                     rss, time.monotonic() - started, code)
                validate_result(result)
                return result
            finally:
                if proc is not None:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait(timeout=2)
                    if proc.stdout is not None:
                        proc.stdout.close()


def main() -> None:
    result = run_probe()
    print(json.dumps({'version': 'phase4a3-canary-v1', **asdict(result),
        'rss_scope': 'one sampled child process; not a process-tree peak or hard ceiling',
        'network_scope': 'canary process, two loopback checks; no Ollama or remote connection'}))


if __name__ == '__main__':
    main()

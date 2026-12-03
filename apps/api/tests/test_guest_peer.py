"""Peer credential checks use connected local sockets, never a model service."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from array import array
import os
import socket
import subprocess
import sys
import tempfile
import time

import pytest

from app.modules.patches import guest_peer
from app.modules.patches.guest_peer import GuestPeerError, PeerBoundSocket


@contextmanager
def connected_pair(**kwargs):
    left, right = socket.socketpair(**kwargs)
    try:
        yield left, right
    finally:
        left.close()
        right.close()


def test_correct_peer_can_be_claimed_only_once():
    with connected_pair() as (left, right):
        bound = PeerBoundSocket(left, expected_pid=os.getpid(), expected_uid=os.getuid())
        right.sendall(b'controlled')
        assert bound.claim() is left
        with pytest.raises(GuestPeerError, match='already_claimed'):
            bound.claim()
        assert left.recv(10) == b'controlled'


@pytest.mark.parametrize(('pid', 'uid'), [(-1, None), (0, None), (True, None), (None, -1), (None, True)])
def test_invalid_expected_credentials_fail_closed(pid, uid):
    with connected_pair() as (left, _):
        with pytest.raises(GuestPeerError):
            PeerBoundSocket(left, expected_pid=os.getpid() if pid is None else pid,
                            expected_uid=os.getuid() if uid is None else uid)


@pytest.mark.parametrize('mismatch', ['pid', 'uid'])
def test_wrong_peer_credentials_are_rejected(mismatch):
    with connected_pair() as (left, _):
        with pytest.raises(GuestPeerError, match='unexpected_guest_peer'):
            PeerBoundSocket(left, expected_pid=os.getpid() + (mismatch == 'pid'),
                            expected_uid=os.getuid() + (mismatch == 'uid'))


def test_unconnected_non_unix_and_non_stream_sockets_are_rejected():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as unconnected:
        with pytest.raises(GuestPeerError):
            PeerBoundSocket(unconnected, expected_pid=os.getpid(), expected_uid=os.getuid())
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as inet:
        with pytest.raises(GuestPeerError):
            PeerBoundSocket(inet, expected_pid=os.getpid(), expected_uid=os.getuid())
    with connected_pair(type=socket.SOCK_DGRAM) as (dgram, _):
        with pytest.raises(GuestPeerError):
            PeerBoundSocket(dgram, expected_pid=os.getpid(), expected_uid=os.getuid())


def test_unsupported_platform_and_closed_peer_fail_closed(monkeypatch):
    with connected_pair() as (left, _):
        monkeypatch.setattr(guest_peer.sys, 'platform', 'unsupported-test-platform')
        with pytest.raises(GuestPeerError, match='unsupported'):
            PeerBoundSocket(left, expected_pid=os.getpid(), expected_uid=os.getuid())
    monkeypatch.undo()
    left, right = socket.socketpair()
    bound = PeerBoundSocket(left, expected_pid=os.getpid(), expected_uid=os.getuid())
    left.close()
    right.close()
    with pytest.raises(GuestPeerError):
        bound.claim()


def test_disconnected_remote_cannot_be_claimed():
    left, right = socket.socketpair()
    try:
        bound = PeerBoundSocket(left, expected_pid=os.getpid(), expected_uid=os.getuid())
        right.close()
        with pytest.raises(GuestPeerError):
            bound.claim()
    finally:
        left.close()
        right.close()


def test_quiet_socket_with_timeout_does_not_block_or_change_mode():
    with connected_pair() as (left, right):
        left.settimeout(1.0)
        started = time.monotonic()
        bound = PeerBoundSocket(left, expected_pid=os.getpid(), expected_uid=os.getuid())
        assert bound.claim() is left
        assert time.monotonic() - started < 0.5
        assert left.gettimeout() == 1.0
        right.sendall(b'unchanged')
        assert left.recv(9) == b'unchanged'


def test_kernel_identifies_peer_in_separate_process():
    # The child creates the tested socketpair after exec and passes one end
    # back over a private control socket, so the remote endpoint really is a
    # different process. No filesystem socket or network endpoint is used.
    code = '''import array, socket, sys
control = socket.socket(fileno=int(sys.argv[1]))
left, right = socket.socketpair()
control.sendmsg([b"x"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [left.fileno()]))])
control.recv(1)
left.close()
right.close()
control.close()
'''
    parent, child = socket.socketpair()
    process = None
    received = None
    try:
        process = subprocess.Popen([sys.executable, '-c', code, str(child.fileno())],
                                   pass_fds=(child.fileno(),), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   cwd=tempfile.gettempdir())
        child.close()
        parent.settimeout(5)
        message, ancillary, _, _ = parent.recvmsg(1, socket.CMSG_SPACE(array('i').itemsize))
        assert message == b'x'
        descriptors = array('i')
        for level, kind, data in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                descriptors.frombytes(data[:len(data) - len(data) % descriptors.itemsize])
        assert len(descriptors) == 1
        received = socket.socket(fileno=descriptors[0])
        with pytest.raises(GuestPeerError, match='unexpected_guest_peer'):
            PeerBoundSocket(received, expected_pid=os.getpid(), expected_uid=os.getuid())
        assert PeerBoundSocket(received, expected_pid=process.pid, expected_uid=os.getuid()).claim() is received
    finally:
        if received is not None:
            received.close()
        parent.close()
        child.close()
        if process is not None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def test_delegated_socket_can_retain_creator_credentials_after_creator_exit():
    """A successful peer check is not proof the reported process still owns the endpoint."""
    code = '''import array, socket, sys
control = socket.socket(fileno=int(sys.argv[1]))
left, right = socket.socketpair()
control.sendmsg([b"x"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [left.fileno(), right.fileno()]))])
left.close()
right.close()
control.close()
'''
    parent, child = socket.socketpair()
    process = None
    delegated = []
    try:
        process = subprocess.Popen([sys.executable, '-c', code, str(child.fileno())],
                                   pass_fds=(child.fileno(),), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   cwd=tempfile.gettempdir())
        child.close()
        parent.settimeout(5)
        message, ancillary, _, _ = parent.recvmsg(1, socket.CMSG_SPACE(2 * array('i').itemsize))
        assert message == b'x'
        descriptors = array('i')
        for level, kind, data in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                descriptors.frombytes(data[:len(data) - len(data) % descriptors.itemsize])
        delegated = [socket.socket(fileno=fd) for fd in descriptors]
        assert len(delegated) == 2
        assert process.wait(timeout=5) == 0
        assert PeerBoundSocket(delegated[0], expected_pid=process.pid, expected_uid=os.getuid()).claim() is delegated[0]
        delegated[1].sendall(b'still-open')
        assert delegated[0].recv(10) == b'still-open'
    finally:
        for endpoint in delegated:
            endpoint.close()
        parent.close()
        child.close()
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_concurrent_claims_have_one_winner():
    with connected_pair() as (left, _):
        bound = PeerBoundSocket(left, expected_pid=os.getpid(), expected_uid=os.getuid())

        def claim():
            try:
                bound.claim()
                return True
            except GuestPeerError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(lambda _: claim(), range(2))) == [False, True]

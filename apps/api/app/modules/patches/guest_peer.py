"""Fail-closed peer check for an already-connected local relay socket.

This primitive is not connected to the report provider or inference guard.  A
matching UID and PID do not authenticate an executable, VM, image, or policy.
The caller must establish and supervise that identity independently.  A peer
can also pass descriptors to another process; this check makes no assertion
about what happens after the kernel reports the peer's credentials. Those
credentials may still refer to a creator that has exited after delegating the
socket; they do not prove that the reported process is currently serving it.
"""
from __future__ import annotations

import ctypes
import errno
import socket
import struct
import sys
from threading import Lock


class GuestPeerError(ValueError):
    """A connected relay peer was unavailable, unexpected, or unsupported."""


def _peer_identity(sock: socket.socket) -> tuple[int, int]:
    """Obtain the kernel-reported peer PID and UID, or fail closed."""
    try:
        if (type(sock) is not socket.socket or sock.family != socket.AF_UNIX
                or sock.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM):
            raise GuestPeerError('invalid_guest_peer')
        # Both socketpair and path-based streams can have an empty peer name.
        # getpeername still raises for a stream that is not connected.
        sock.getpeername()
        # Call libc directly: Python's socket.recv may first wait for the
        # socket's configured timeout even when MSG_DONTWAIT is supplied.
        # This probe never consumes bytes or changes the caller's socket mode.
        libc = ctypes.CDLL(None, use_errno=True)
        recv = libc.recv
        recv.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        recv.restype = ctypes.c_ssize_t
        byte = ctypes.c_ubyte()
        result = recv(sock.fileno(), ctypes.byref(byte), 1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        if result == 0 or (result < 0 and ctypes.get_errno() not in (errno.EAGAIN, errno.EWOULDBLOCK)):
            raise GuestPeerError('invalid_guest_peer')
        if sys.platform == 'darwin':
            # SDK <sys/un.h>: SOL_LOCAL=0, LOCAL_PEERPID=2.  Python does not
            # expose these constants or getpeereid on all supported macOS builds.
            peer_pid = struct.unpack('=i', sock.getsockopt(0, 2, 4))[0]
            getpeereid = libc.getpeereid
            getpeereid.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint),
                                   ctypes.POINTER(ctypes.c_uint)]
            getpeereid.restype = ctypes.c_int
            uid, gid = ctypes.c_uint(), ctypes.c_uint()
            if getpeereid(sock.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0:
                raise GuestPeerError('invalid_guest_peer')
            peer_uid = uid.value
        elif sys.platform.startswith('linux') and hasattr(socket, 'SO_PEERCRED'):
            peer_pid, peer_uid, _ = struct.unpack('=3i', sock.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('=3i')))
        else:
            raise GuestPeerError('unsupported_guest_peer_platform')
        if peer_pid <= 0 or peer_uid < 0:
            raise GuestPeerError('invalid_guest_peer')
        return peer_pid, peer_uid
    except GuestPeerError:
        raise
    except (OSError, ValueError, TypeError, AttributeError, struct.error):
        raise GuestPeerError('invalid_guest_peer') from None


class PeerBoundSocket:
    """Check an explicit PID/UID and permit one claim of this wrapper.

    The check is repeated at claim time. One-shot applies to this wrapper only;
    it is not the durable one-use inference approval enforced by PilotLedger.
    """

    def __init__(self, sock: socket.socket, *, expected_pid: int, expected_uid: int):
        if (type(expected_pid) is not int or expected_pid <= 0
                or type(expected_uid) is not int or expected_uid < 0):
            raise GuestPeerError('invalid_guest_peer')
        self._socket = sock
        self._expected = (expected_pid, expected_uid)
        self._lock = Lock()
        self._claimed = False
        self._check()

    def _check(self) -> None:
        if _peer_identity(self._socket) != self._expected:
            raise GuestPeerError('unexpected_guest_peer')

    def claim(self) -> socket.socket:
        with self._lock:
            if self._claimed:
                raise GuestPeerError('guest_peer_already_claimed')
            self._check()
            self._claimed = True
            return self._socket

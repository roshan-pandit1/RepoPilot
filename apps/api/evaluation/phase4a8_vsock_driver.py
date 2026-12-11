"""Run the fixed, offline Linux boot and virtio diagnostic.

The Swift probe must be compiled and signed with Apple's virtualization
entitlement. This driver is not an inference transport or authorization check.
"""
from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

IDENTITY_COMMAND = b"printf '\\nRP4A8_KERNEL='; /usr/bin/uname -r; /usr/bin/cat /etc/os-release; printf '\\nRP4A8_OS_END\\n'\n"
EXCHANGE_COMMANDS = b'''/usr/bin/python3 - <<'RP4A8_PY'
import socket
try:
    server = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    server.settimeout(25)
    server.bind((socket.VMADDR_CID_ANY, 19092))
    server.listen(1)
    print('RP4A8_GUEST_LISTENER=READY', flush=True)
    unbound = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    unbound.settimeout(3)
    try:
        unbound.connect((socket.VMADDR_CID_HOST, 19094))
        print('RP4A8_UNBOUND_PORT=FAIL', flush=True)
    except OSError as exc:
        print('RP4A8_UNBOUND_ERROR=' + type(exc).__name__, flush=True)
        print('RP4A8_UNBOUND_PORT=PASS', flush=True)
    finally:
        unbound.close()
    for label, request, expected in [('VALID', b'HELLO\\n', b'CONTROLLED\\n'), ('INVALID', b'NOPE\\n', b'REJECT\\n')]:
        client = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
        client.settimeout(5)
        client.connect((socket.VMADDR_CID_HOST, 19091))
        client.sendall(request)
        reply = b''
        while not reply.endswith(b'\\n') and len(reply) < 64:
            part = client.recv(64 - len(reply))
            if not part:
                break
            reply += part
        closed = client.recv(1) == b''
        client.close()
        print('RP4A8_' + label + '=' + ('PASS' if reply == expected and closed else 'FAIL'), flush=True)
    incoming, _ = server.accept()
    incoming.settimeout(5)
    request = b''
    while not request.endswith(b'\\n') and len(request) < 64:
        part = incoming.recv(64 - len(request))
        if not part:
            break
        request += part
    incoming.sendall(b'CONTROLLED\\n' if request == b'HELLO\\n' else b'REJECT\\n')
    incoming.close()
    server.close()
    print('RP4A8_HOST_REQUEST=' + ('PASS' if request == b'HELLO\\n' else 'FAIL'), flush=True)
except Exception as exc:
    print('RP4A8_VSOCK_ERROR=' + type(exc).__name__ + ':' + str(exc), flush=True)
RP4A8_PY
printf '\\nRP4A8_EXCHANGE_DONE\\n'
'''


def _line_present(data: bytes, marker: bytes) -> bool:
    return re.search(rb'(?m)^' + re.escape(marker) + rb'\r?$', data) is not None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('kernel', type=Path)
    parser.add_argument('image', type=Path)
    parser.add_argument('evidence_dir', type=Path, help='new directory under a private owned parent')
    args = parser.parse_args()
    if not all(path.is_absolute() for path in (args.binary, args.kernel, args.image, args.evidence_dir)):
        parser.error('all paths must be absolute')
    parent = args.evidence_dir.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        parser.error('evidence parent must be an owned, non-writable-by-others directory')
    args.evidence_dir.mkdir(mode=0o700)
    serial = args.evidence_dir / 'serial.log'
    events = args.evidence_dir / 'events.log'
    guest_workspace = args.evidence_dir / 'guest'
    with serial.open('xb') as output, events.open('xb') as errors:
        os.chmod(serial, 0o600)
        os.chmod(events, 0o600)
        process = subprocess.Popen(
            [str(args.binary), str(args.kernel), str(args.image), str(guest_workspace)],
            stdin=subprocess.PIPE, stdout=output, stderr=errors, start_new_session=True,
        )
        deadline = time.monotonic() + 120
        identity_sent = False
        exchange_sent = False
        shutdown = False
        reason = 'process_exit'
        try:
            while process.poll() is None:
                if os.fstat(output.fileno()).st_size > 2 * 1024 * 1024:
                    reason = 'serial_output_limit'
                    process.terminate()
                    break
                if time.monotonic() > deadline:
                    reason = 'supervisor_deadline'
                    process.terminate()
                    break
                guest_output = serial.read_bytes()
                host_events = events.read_bytes()
                if (not identity_sent and b'Run /bin/sh as init process' in guest_output
                        and b'virtio_listener=registered' in host_events):
                    assert process.stdin is not None
                    process.stdin.write(IDENTITY_COMMAND)
                    process.stdin.flush()
                    identity_sent = True
                if identity_sent and not exchange_sent and _line_present(guest_output, b'RP4A8_OS_END'):
                    assert process.stdin is not None
                    process.stdin.write(EXCHANGE_COMMANDS)
                    process.stdin.flush()
                    exchange_sent = True
                if (exchange_sent and not shutdown and _line_present(guest_output, b'RP4A8_EXCHANGE_DONE')
                        and b'host_to_guest=' in host_events):
                    assert process.stdin is not None
                    process.stdin.write(b'/sbin/poweroff -ff\n')
                    process.stdin.flush()
                    shutdown = True
                time.sleep(0.25)
        except BrokenPipeError:
            reason = 'guest_input_closed'
        try:
            result = process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            result = process.wait(timeout=5)
    guest_output = serial.read_bytes()
    host_events = events.read_bytes()
    checks = {
        'kernel': _line_present(guest_output, b'RP4A8_KERNEL=7.0.14-linuxkit'),
        'readonly_root': b'VFS: Mounted root (ext4 filesystem) readonly' in guest_output,
        'debian_identity': b'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"' in guest_output,
        'unbound_port_failed': _line_present(guest_output, b'RP4A8_UNBOUND_PORT=PASS'),
        'guest_valid': _line_present(guest_output, b'RP4A8_VALID=PASS'),
        'guest_invalid_rejected': _line_present(guest_output, b'RP4A8_INVALID=PASS'),
        'host_request': _line_present(guest_output, b'RP4A8_HOST_REQUEST=PASS'),
        'host_valid': b'host_fixture_valid=responded' in host_events,
        'host_invalid': b'host_fixture_invalid=rejected' in host_events,
        'host_reply_closed': b'host_to_guest=responded_and_closed' in host_events,
        'guest_shutdown': b'guest_shutdown=observed' in host_events,
    }
    summary = [f'{name}={"PASS" if passed else "FAIL"}' for name, passed in checks.items()]
    summary.append(f'reason={reason} exit={result} identity_sent={identity_sent} '
                   f'exchange_sent={exchange_sent} shutdown_sent={shutdown}')
    summary.append(f'checks={len(checks)} passed={sum(checks.values())} failed={len(checks) - sum(checks.values())}')
    summary_path = args.evidence_dir / 'summary.txt'
    with summary_path.open('x', encoding='utf-8') as handle:
        os.chmod(summary_path, 0o600)
        handle.write('\n'.join(summary) + '\n')
    print('\n'.join(summary))
    return 0 if result == 0 and reason == 'process_exit' and all(checks.values()) else 1


if __name__ == '__main__':
    sys.exit(main())

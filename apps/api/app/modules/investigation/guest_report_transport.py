"""Operator-bound worker transport to an enrolled, private ARM64 guest.

A private child and its VM are created per job. No host listener, DNS, HTTP proxy
or network endpoint is selected by the job. Controlled and reasoning operations require separate identities and signed guest builds.
"""
import asyncio
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
import struct
import sys

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.modules.patches.inference_ledger import BOUND_VERSIONS, REASONING_VERSION, LedgerError, PilotLedger, canonical_identity

# Enroll only the reviewed hardened controlled build; a metadata or inference build cannot match.
CONTROLLED_CDHASH = 'cc3f6323ff60b4aed57debbc93ca3eaeee0b8793'
ROUTES = (('GET', '/api/status'), ('GET', '/api/tags'), ('POST', '/api/show'), ('POST', '/api/chat'))


class GuestReportTransport(httpx.AsyncBaseTransport):
    def __init__(self, directory: Path, identity: dict, *, fault="none", reasoning_cdhash=""):
        if sys.platform != 'darwin' or identity.get('version') not in BOUND_VERSIONS:
            raise LedgerError('guest_transport_unavailable')
        self._reasoning = identity['version'] == REASONING_VERSION
        if self._reasoning:
            if (not re.fullmatch('[0-9a-f]{40}', reasoning_cdhash) or reasoning_cdhash == CONTROLLED_CDHASH
                    or reasoning_cdhash != identity.get("supervisor_cdhash") or fault != "none"):
                raise LedgerError('reasoning_guest_not_enrolled')
        elif reasoning_cdhash:
            raise LedgerError('guest_identity_invalid')
        self._response_kind = identity['response_kind'] if self._reasoning else 'controlled'
        self._cdhash = reasoning_cdhash if self._reasoning else CONTROLLED_CDHASH
        self.identity_digest = sha256(canonical_identity(identity)).hexdigest()
        if fault not in ('none', 'unavailable', 'invalid'):
            raise LedgerError('invalid_guest_configuration')
        self._fault = fault
        self._request_digest = identity['request_sha256']
        self._nonce = secrets.token_hex(32)
        self._dir = directory
        self._step = 0
        self._process = None
        self._closed = False
        self._signature = None

    async def _verify(self, target):
        requirement = '=cdhash H"' + self._cdhash + '"'
        verifier = await asyncio.create_subprocess_exec(
            '/usr/bin/codesign', '--verify', '--strict', '-R' + requirement, target,
            env={'PATH': '/usr/bin:/bin'}, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            if await asyncio.wait_for(verifier.wait(), 3) != 0:
                raise LedgerError('guest_identity_invalid')
        finally:
            if verifier.returncode is None:
                verifier.kill()
                await verifier.wait()

    async def _open(self):
        try:
            st = self._dir.lstat()
            if (not self._dir.is_absolute() or self._dir.resolve() != self._dir
                    or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077):
                raise LedgerError('guest_transport_unavailable')
            for name in ['guest-runtime', 'kernel', 'guest.raw', 'runtime.udf']:
                st = (self._dir/name).lstat()
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
                    raise LedgerError('guest_transport_unavailable')
            binary = str(self._dir/'guest-runtime')
            await self._verify(binary)
            self._process = await asyncio.create_subprocess_exec(
                binary, str(self._dir/'kernel'), str(self._dir/'guest.raw'), str(self._dir/'runtime.udf'),
                env={'PATH': '/usr/bin:/bin'}, cwd='/', stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, start_new_session=True, close_fds=True)
            # Verify the running code requirement before delivering even a metadata request.
            await self._verify(str(self._process.pid))
            if self._reasoning:
                self._challenge = await self._process.stdout.readexactly(32)
        except OSError:
            raise LedgerError('guest_transport_unavailable') from None

    async def handle_async_request(self, request):
        if (self._closed or self._step >= len(ROUTES)
                or (request.method, request.url.path) != ROUTES[self._step]
                or len(request.content) > 16384):
            raise LedgerError('invalid_guest_request')
        if self._step == 3 and sha256(request.content).hexdigest() != self._request_digest:
            raise LedgerError('approved_identity_mismatch')
        if self._process is None:
            await self._open()
        proc = self._process
        path = request.url.path
        frame = {'identity': self.identity_digest, 'chat_digest': self._request_digest,
                             'nonce': self._nonce, 'fault': self._fault, 'method': request.method, 'path': path,
                             'body': base64.b64encode(request.content).decode('ascii')}
        if self._reasoning and path == '/api/chat':
            if self._signature is None:
                raise LedgerError('guest_claim_unavailable')
            frame['signature'], self._signature = self._signature, None
        packet = json.dumps(frame).encode()
        try:
            proc.stdin.write(struct.pack('!I', len(packet)) + packet)
            await proc.stdin.drain()
            size, = struct.unpack('!I', await proc.stdout.readexactly(4))
            if not 0 < size <= 98304:
                raise ValueError
            reply = json.loads(await proc.stdout.readexactly(size))
            if (set(reply) != {'identity', 'nonce', 'path', 'status', 'kind', 'data'}
                    or reply['identity'] != self.identity_digest or reply['nonce'] != self._nonce
                    or reply['path'] != path or reply['kind'] != self._response_kind
                    or type(reply['status']) is not int or not 100 <= reply['status'] <= 599
                    or not isinstance(reply['data'], dict)):
                raise ValueError
            self._step += 1
            if self._step == len(ROUTES):
                proc.stdin.close()
                if await proc.wait() != 0 or await proc.stdout.read(1):
                    raise ValueError
            return httpx.Response(reply['status'], json=reply['data'], request=request)
        except (OSError, EOFError, ValueError, TypeError, RecursionError):
            raise httpx.TransportError('guest_response_unavailable') from None

    def authorize_claim(self, ledger, identity, token):
        if (type(ledger) is not PilotLedger or not self._reasoning or self._step != 3
                or self._closed or self.identity_digest != sha256(canonical_identity(identity)).hexdigest()):
            raise LedgerError('guest_claim_unavailable')
        ledger.begin_guest_handoff(identity, token)
        # GuardedPilotTransport calls the inner chat transport only after the durable claim.
        # The non-exported worker credential never enters the VM, its images, or a frame.
        try:
            fd = os.open(self._dir/'worker.ed25519', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as key:
                st = os.fstat(key.fileno())
                if (not stat.S_ISREG(st.st_mode) or st.st_size != 32 or st.st_uid != os.getuid()
                        or st.st_nlink != 1 or st.st_mode & 0o077):
                    raise LedgerError('worker_signer_unavailable')
                signer = Ed25519PrivateKey.from_private_bytes(key.read(33))
            message = (b'repopilot-guest-claimed-chat-v1\0' + self._challenge
                       + self.identity_digest.encode('ascii') + self._request_digest.encode('ascii'))
            self._signature = base64.b64encode(signer.sign(message)).decode('ascii')
        except (OSError, ValueError):
            raise LedgerError('worker_signer_unavailable') from None

    async def aclose(self):
        self._closed = True
        proc = self._process
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()

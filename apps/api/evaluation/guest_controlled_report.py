"""Bounded report relay for separately signed controlled and reasoning guest profiles."""
import base64
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import socket
import struct
import sys
from threading import Thread
import time

from guest_cgroup import ServiceTree, initialize

MODEL = 'qwen2.5-coder:7b'
DIGEST = 'dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364'
ROUTES = (('GET', '/api/status'), ('GET', '/api/tags'), ('POST', '/api/show'), ('POST', '/api/chat'))


def exact(sock, length):
    result = bytearray()
    while len(result) < length:
        part = sock.recv(length - len(result))
        if not part:
            raise EOFError('incomplete guest frame')
        result.extend(part)
    return bytes(result)


def provider_http(method, path, body, port):
    """One request, fixed loopback address, bounded reads and no redirects or retries."""
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=2 if path != '/api/chat' else 30)
    try:
        conn.request(method, path, body=body or None, headers={'Content-Type': 'application/json'})
        result = conn.getresponse()
        raw = result.read(65537)
        if len(raw) > 65536:
            raise ValueError('oversized provider reply')
        return result.status, json.loads(raw)
    finally:
        conn.close()


def response(index, body, live_metadata=False):
    if live_metadata and index < 3:
        method, path = ROUTES[index]
        if (index == 2 and json.loads(body) != {'model': MODEL}) or (index < 2 and body):
            raise ValueError('invalid metadata request')
        status, result = provider_http(method, path, body, 11434)
        if status != 200:
            raise ValueError('daemon metadata unavailable')
        return result
    if index < 2 and body:
        raise ValueError('unexpected metadata body')
    if index == 0:
        return {'cloud': {'disabled': True}}
    if index == 1:
        return {'models': [{'name': MODEL, 'digest': DIGEST, 'size': 4683074048, 'details': {'format': 'gguf'}}]}
    data = json.loads(body)
    if data.get('model') != MODEL:
        raise ValueError('unexpected model')
    if index == 2:
        return {'details': {'format': 'gguf'}, 'capabilities': ['completion']}
    context = json.loads(data['messages'][1]['content'])
    evidence = context['evidence']
    hypotheses = []
    if evidence:
        ref = {key: evidence[0][key] for key in ('chunk_id', 'snapshot_id', 'commit_sha', 'start_line', 'end_line')}
        hypotheses.append({'title': 'Controlled synthetic observation', 'explanation': 'Inspect the supplied fixture.',
                           'observations': [], 'missing_or_contradictory': ['Runtime behavior is unknown.'],
                           'evidence': [ref], 'contradictory_evidence': []})
    draft = {'summary': 'Controlled Virtio guest response.', 'hypotheses': hypotheses,
             'missing_evidence': ['Runtime behavior is unknown.'], 'next_steps': ['Inspect the fixture.'],
             'warnings': ['No model inference occurred.']}
    return {'model': MODEL, 'done': True, 'done_reason': 'stop', 'prompt_eval_count': 0, 'eval_count': 0,
            'message': {'role': 'assistant', 'content': json.dumps(draft)}}


def controlled_chat(body, fault):
    # Create the listener before starting the client; an ephemeral port avoids
    # stale services. The handler accepts only this request's exact bytes.
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if (self.path != '/api/chat' or self.headers.get('Content-Length') != str(len(body))
                    or self.rfile.read(len(body)) != body):
                self.send_error(400)
                return
            data = response(3, body) if fault == 'none' else {'error': 'synthetic provider failure'}
            raw = json.dumps(data).encode()
            self.send_response(503 if fault == 'unavailable' else 200)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with HTTPServer(('127.0.0.1', 0), Handler) as fixture:
        fixture.timeout = 2
        worker = Thread(target=fixture.handle_request, daemon=True)
        worker.start()
        try:
            return provider_http('POST', '/api/chat', body, fixture.server_port)
        finally:
            worker.join(timeout=3)
            if worker.is_alive():
                raise TimeoutError('fixture did not close')


def listen():
    server = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    server.bind((socket.VMADDR_CID_ANY, 19093))
    server.listen(1)
    return server


def serve(*, live_metadata, listener=None, reasoning=False):
    with listener or listen() as server:
        server.settimeout(20)
        print('RP_GUEST_READY', flush=True)
        conn, peer = server.accept()
        with conn:
            if peer[0] != socket.VMADDR_CID_HOST:
                raise ValueError('unexpected vsock peer')
            conn.settimeout(10)
            binding = None
            for index, (method, path) in enumerate(ROUTES):
                size, = struct.unpack('!I', exact(conn, 4))
                if not 0 < size <= 32768:
                    raise ValueError('invalid request size')
                frame = json.loads(exact(conn, size))
                if set(frame) != {'identity', 'chat_digest', 'path', 'method', 'body', 'nonce', 'fault'}:
                    raise ValueError('invalid request keys')
                scope = (frame['identity'], frame['chat_digest'], frame['nonce'], frame['fault'])
                if any(not re.fullmatch('[0-9a-f]{64}', v) for v in scope[:3]) or frame['fault'] not in ('none', 'unavailable', 'invalid'):
                    raise ValueError('invalid scope')
                if index == 0:
                    binding = scope
                if scope != binding or frame['method'] != method or frame['path'] != path:
                    raise ValueError('changed request binding')
                body = base64.b64decode(frame['body'], validate=True)
                if index == 3 and hashlib.sha256(body).hexdigest() != frame['chat_digest']:
                    raise ValueError('chat digest mismatch')
                if index == 3:
                    if reasoning:
                        if not live_metadata or frame['fault'] != 'none':
                            raise ValueError('reasoning profile requires pinned daemon')
                        status, data = provider_http(method, path, body, 11434)
                    else:
                        status, data = controlled_chat(body, frame['fault'])
                else:
                    status, data = 200, response(index, body, live_metadata)
                reply = json.dumps({'identity': scope[0], 'nonce': scope[2], 'path': path, 'status': status,
                                    'kind': 'ollama' if reasoning else 'controlled', 'data': data}).encode()
                conn.sendall(struct.pack('!I', len(reply)) + reply)


def run_relay(*, live_metadata=False, listener_fd=None, reasoning=False):
    if not live_metadata and Path('/sys/class/block/vdb').exists():
        raise ValueError('additional media on controlled service')
    tree = ServiceTree('reportfixture', memory=64 << 20, tasks=8, quota=100000)
    try:
        tree.start(['/usr/bin/python3', '-B', '/run/guest_controlled_report.py',
                    'reasoning' if reasoning else 'daemon-metadata' if live_metadata else 'controlled', str(listener_fd)],
                   env={'PATH': '/usr/bin:/bin'}, timeout=30, uid=65533,
                   pass_fds=(listener_fd,) if listener_fd is not None else ())
        while tree.proc.poll() is None:
            if time.monotonic() >= tree.deadline:
                raise TimeoutError('controlled guest timed out')
            time.sleep(.05)
        if tree.proc.returncode != 0:
            raise RuntimeError('guest exchange failed')
    finally:
        final = tree.close()
        print('RP_RESULT ' + json.dumps({'check': 'controlled_guest_cleanup', **final}), flush=True)


def run():
    initialize()
    run_relay()


if __name__ == '__main__':
    try:
        serve(live_metadata=sys.argv[1] in ('daemon-metadata', 'reasoning'), reasoning=sys.argv[1] == 'reasoning',
              listener=socket.socket(fileno=int(sys.argv[2])) if sys.argv[2] != 'None' else None)
    except (ValueError, OSError, EOFError, KeyError, TypeError):
        sys.exit(1)

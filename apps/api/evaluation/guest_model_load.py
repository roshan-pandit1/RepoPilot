"""Fixed empty-message load/unload diagnostic for a separately approved offline guest.

The rehearsal uses a private HTTP responder. The supervised executable chooses its
mode at build time, accepts no request payload, and exposes no virtio listener.
"""
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
from threading import Thread
import time

from guest_ollama_metadata import MODEL, REGISTRY
from guest_profile import SERVICE_GIB
from guest_resource_checks import emit
from guest_pressure_samples import phase


def exchange(port, method, path, payload=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=110)
    try:
        body = json.dumps(payload).encode() if payload is not None else None
        conn.request(method, path, body=body, headers={'Content-Type': 'application/json'})
        response = conn.getresponse()
        raw = response.read(65537)
        if response.status != 200 or len(raw) > 65536:
            raise ValueError('load operation unavailable')
        result = json.loads(raw)
        if not isinstance(result, dict) or 'error' in result:
            raise ValueError('invalid load response')
        return result
    finally:
        conn.close()


def transition(port, reason):
    # This module has no path for messages, prompts, tools or other model names.
    payload = {'model': MODEL, 'messages': [], 'stream': False,
               'keep_alive': '30s' if reason == 'load' else 0, 'options': {'num_ctx': 8192}}
    reply = exchange(port, 'POST', '/api/chat', payload)
    if (reply.get('model') != MODEL or reply.get('done') is not True or reply.get('done_reason') != reason
            or reply.get('eval_count', 0) != 0 or reply.get('prompt_eval_count', 0) != 0
            or reply.get('message', {}).get('content', '') or reply.get('message', {}).get('thinking', '')
            or reply.get('message', {}).get('tool_calls')):
        raise ValueError('unexpected output from empty-message operation')


def observe(port):
    if exchange(port, 'GET', '/api/ps').get('models') != []:
        raise ValueError('model already loaded')
    phase('load_requested')
    started = time.monotonic()
    transition(port, 'load')
    load_seconds = time.monotonic() - started
    phase('load_acknowledged')
    rows = exchange(port, 'GET', '/api/ps').get('models')
    if (not isinstance(rows, list) or len(rows) != 1 or rows[0].get('name') != MODEL
            or rows[0].get('digest') != REGISTRY):
        raise ValueError('resident model identity unavailable')
    phase('resident_identity_verified')
    phase('unload_requested')
    started = time.monotonic()
    transition(port, 'unload')
    while exchange(port, 'GET', '/api/ps').get('models') != []:
        if time.monotonic() - started >= 5:
            raise TimeoutError('model remained resident')
        time.sleep(.05)
    unloaded = time.monotonic() - started
    phase('empty_residency_verified')
    return {'load_seconds': load_seconds, 'unload_seconds': unloaded,
            'resident_digest': REGISTRY, 'models_after_unload': 0}


@contextmanager
def rehearsal_service():
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != '/api/ps':
                self.send_error(404)
                return
            rows = [{'name': MODEL, 'digest': REGISTRY}] if self.server.resident else []
            self.send({'models': rows})

        def do_POST(self):
            expected = {'model': MODEL, 'messages': [], 'stream': False, 'options': {'num_ctx': 8192},
                        'keep_alive': 0 if self.server.resident else '30s'}
            size = int(self.headers['Content-Length'])
            if self.path != '/api/chat' or not 0 < size <= 512 or json.loads(self.rfile.read(size)) != expected:
                self.send_error(400)
                return
            self.server.resident = not self.server.resident
            self.send({'model': MODEL, 'done': True, 'done_reason': 'load' if self.server.resident else 'unload'})

    with HTTPServer(('127.0.0.1', 0), Fixture) as fixture:
        fixture.resident = False
        thread = Thread(target=fixture.serve_forever, daemon=True)
        thread.start()
        try:
            yield fixture.server_port
        finally:
            fixture.shutdown()
            thread.join(2)


if __name__ == '__main__':
    if sys.argv[1:] == ['rehearsal']:
        with rehearsal_service() as port:
            emit('controlled_load_rehearsal', observe(port))
    elif sys.argv[1:] == ['load-only']:
        group = Path('/sys/fs/cgroup/ollamaservice')
        if (sys.platform != 'linux' or os.geteuid() != 0
                or 'repopilot.qualification=1' not in Path('/proc/cmdline').read_text().split()
                or os.stat('/proc/self/ns/net').st_ino == os.stat('/proc/1/ns/net').st_ino
                or not (group/'cgroup.procs').read_text().strip()
                or (group/'memory.max').read_text().strip() != str(SERVICE_GIB << 30)
                or (group/'cpu.max').read_text().strip() != '300000 100000'
                or (group/'pids.max').read_text().strip() != '128'
                or (group/'memory.swap.max').read_text().strip() != '0'):
            raise SystemExit('supervised, isolated load-only guest required')
        emit('model_load_qualification', observe(11434))
    else:
        raise SystemExit('dedicated load stage required')

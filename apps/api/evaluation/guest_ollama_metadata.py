"""Supervise the pinned guest daemon. The worker relay and separate load check are exclusive."""
import ctypes
import hashlib
import http.client
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import time

from guest_cgroup import ServiceTree
from guest_resource_checks import emit

from guest_profile import PROFILE, SERVICE_GIB

MODEL = PROFILE.model
REGISTRY = PROFILE.manifest
LOCAL = PROFILE.local_manifest
TAG_PATH = 'manifests/registry.ollama.ai/library/' + MODEL.replace(':', '/')
BINARY = '645f7c676bac5d81332c43e5ef9d3acd792bc4391404582301c3f29eaf06c3ee'


def metadata(tree, route):
    if route not in ('/api/version', '/api/status', '/api/tags', '/api/ps'):
        raise ValueError('metadata path required')
    tree.check()
    conn = http.client.HTTPConnection('127.0.0.1', 11434, timeout=1)
    try:
        conn.request('GET', route)
        r = conn.getresponse()
        data = r.read(65537)
        if r.status != 200 or len(data) > 65536:
            # Only disclose paths below this fresh synthetic model-index root.
            names = re.findall(rb'/run/pinned-models[/a-zA-Z0-9_.-]*', data[:512])
            reason = 'permission denied ' + ','.join(n.decode() for n in names) if b'permission denied' in data.lower() else 'rejected'
            raise ValueError(f'{route} status={r.status} bytes={len(data)} {reason}')
        return json.loads(data)
    finally:
        conn.close()


def cpu_runtime(media):
    # hdiutil's UDF view does not preserve the archive's Linux SONAME links.
    # Use the exact archive link targets in a bounded, read-only executable view.
    dest = Path('/run/cpu')
    dest.mkdir(mode=0o755)
    subprocess.run(['/usr/bin/mount', '-t', 'tmpfs', '-o', 'size=96m,nodev,nosuid,mode=755',
                    'tmpfs', str(dest)], check=True)
    (dest/'bin').mkdir()
    lib = dest/'lib/ollama'
    lib.mkdir(parents=True)
    shutil.copyfile(media/'bin/ollama', dest/'bin/ollama')
    (dest/'bin/ollama').chmod(0o555)
    aliases = {'libggml-base.so': 'libggml-base.so.0', 'libggml-base.so.0': 'libggml-base.so.0.29.0',
               'libggml.so': 'libggml.so.0', 'libggml.so.0': 'libggml.so.0.29.0',
               'libgomp.so.1': 'libgomp.so.1.0.0', 'libllama-common.so': 'libllama-common.so.0',
               'libllama-common.so.0': 'libllama-common.so.0.9.0', 'libllama.so': 'libllama.so.0',
               'libllama.so.0': 'libllama.so.0.9.0', 'libmtmd.so': 'libmtmd.so.0',
               'libmtmd.so.0': 'libmtmd.so.0.9.0'}
    for path in (media/'lib/ollama').iterdir():
        if path.name in aliases:
            continue
        if not path.is_file() or path.is_symlink():
            raise ValueError('unexpected CPU archive entry')
        shutil.copyfile(path, lib/path.name)
        (lib/path.name).chmod(0o555)
    for name, target in aliases.items():
        (lib/name).symlink_to(target)
    if not all((lib/name).is_file() for name in aliases):
        raise ValueError('CPU library target missing')
    subprocess.run(['/usr/bin/mount', '-o', 'remount,ro,nodev,nosuid', str(dest)], check=True)
    return dest


def verify_blobs_and_serve():
    # First-touch file cache for model data is charged to the same memory cgroup
    # as Ollama. Evict the clean streaming verification window as we advance.
    membership = Path('/proc/self/cgroup').read_text().strip()
    if os.geteuid() != 65534 or membership != '0::/ollamaservice':
        raise RuntimeError('enrolled service cgroup required')
    media = Path('/mnt/models')
    raw = (media/TAG_PATH).read_bytes()
    if hashlib.sha256(raw).hexdigest() != LOCAL:
        raise ValueError('retained manifest changed')
    manifest = json.loads(raw)
    for entry in [manifest['config'], *manifest['layers']]:
        digest = entry['digest'].removeprefix('sha256:')
        if not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError('invalid blob digest')
        with (media/'blobs'/('sha256-' + digest)).open('rb', buffering=0) as handle:
            hashed = hashlib.sha256()
            offset = 0
            while block := handle.read(4 << 20):
                hashed.update(block)
                os.posix_fadvise(handle.fileno(), offset, len(block), os.POSIX_FADV_DONTNEED)
                offset += len(block)
            if offset != entry['size'] or hashed.hexdigest() != digest:
                raise ValueError('model artifact mismatch')
    binary = '/run/cpu/bin/ollama'
    os.execv(binary, [binary, 'serve'])


def run(*, relay=False, load_stage=None, reasoning=False):
    if load_stage not in (None, 'rehearsal', 'load-only') or (relay and load_stage) or (reasoning and not relay):
        raise ValueError('invalid guest operation')
    media = Path('/mnt')
    tag = media / 'models' / TAG_PATH
    with (media/'bin/ollama').open('rb') as binary:
        if hashlib.file_digest(binary, 'sha256').hexdigest() != BINARY:
            raise ValueError('incorrect daemon')
    if hashlib.sha256(tag.read_bytes()).hexdigest() != LOCAL:
        raise ValueError('incorrect retained tag')
    manifest = json.loads(tag.read_bytes())
    # Resolve the CPU runner's dynamic dependencies without running the runner or reading model tensors.
    runtime = cpu_runtime(media)
    for relative in ('llama-server', 'libllama-server-impl.so', 'libggml-cpu-armv8.0_1.so'):
        binary = str(runtime/'lib/ollama'/relative)
        loader = subprocess.run(['/lib/ld-linux-aarch64.so.1', '--list', binary],
                                env={'LD_LIBRARY_PATH': str(runtime/'lib/ollama')}, capture_output=True, timeout=2)
        if loader.returncode or b'not found' in loader.stdout:
            detail = re.search(rb'[^\r\n]{1,210}', loader.stderr)
            raise ValueError('CPU dependency unresolved: ' + relative + ' ' +
                             (detail[0].decode(errors='replace') if detail else 'loader exit ' + str(loader.returncode)))
    emit('cpu_loader', {'resolved': 3})
    home = Path('/run/ollama')
    home.mkdir(mode=0o700)
    os.chown(home, 65534, 65534)
    # The daemon can read its pinned model indexes. Its writable home is separate.
    models = Path('/run/pinned-models')
    target = models / tag.relative_to(media / 'models')
    target.parent.mkdir(parents=True)
    registry_bytes = (media/'models/blobs'/('sha256-' + REGISTRY)).read_bytes()
    registry = json.loads(registry_bytes)
    if registry['config'] != manifest['config'] or registry['layers'] != manifest['layers'][:-1]:
        raise ValueError('registry layers differ')
    target.write_bytes(registry_bytes)
    (models/'blobs').symlink_to(media/'models/blobs')
    target.chmod(0o444)
    # Ollama enumerates both indexes. Pre-create the empty v2 index without
    # granting the daemon write access to the pinned legacy index or its parent.
    (models / 'manifests-v2').mkdir(mode=0o755)
    # Leave only the supervisor and its children in the private loopback namespace.
    # Bind vsock first, then pass the listener FD exclusively to the separate relay UID.
    listener = None
    if relay:
        from guest_controlled_report import listen
        listener = listen()
    if ctypes.CDLL(None).unshare(0x40000000) != 0:  # CLONE_NEWNET
        raise RuntimeError('private network namespace unavailable')
    if os.stat('/proc/self/ns/net').st_ino == os.stat('/proc/1/ns/net').st_ino:
        raise RuntimeError('unexpected shared network namespace')
    subprocess.run(['/usr/sbin/ip', 'link', 'set', 'lo', 'up'], check=True)
    interfaces = json.loads(subprocess.check_output(['/usr/sbin/ip', '-j', 'address']))
    emit('network', {'links': {i['ifname']: i['flags'] for i in interfaces}})
    for interface in interfaces:
        name = interface['ifname']
        if name != 'lo' and ('UP' in interface['flags'] or interface['addr_info']
                or (Path('/sys/class/net') / name).resolve().parent != Path('/sys/devices/virtual/net')
                or (Path('/sys/class/net') / name / 'device').exists()):
            raise ValueError('unexpected guest interface: ' + name)
    for family in ['-4', '-6']:
        routes = json.loads(subprocess.check_output(['/usr/sbin/ip', '-j', family, 'route', 'show', 'table', 'all']))
        if any(route.get('dev') != 'lo' for route in routes):
            raise ValueError('unexpected guest route')
    # This is the guest's new network namespace. Only its trusted metadata supervisor
    # and separate relay UID may initiate TCP connections to the model API.
    firewall = '/usr/sbin/iptables-legacy'
    for uid in ['0', '65533']:
        subprocess.run([firewall, '-A', 'OUTPUT', '-o', 'lo', '-p', 'tcp', '--dport', '11434',
                        '-m', 'owner', '--uid-owner', uid, '-j', 'ACCEPT'], check=True, timeout=2)
    subprocess.run([firewall, '-A', 'OUTPUT', '-p', 'tcp', '--dport', '11434', '-j', 'REJECT'],
                   check=True, timeout=2)
    limits = dict(memory=(SERVICE_GIB << 30) if relay or load_stage or SERVICE_GIB == 3 else (384 << 20), tasks=128 if relay or load_stage or SERVICE_GIB == 3 else 64,
                  quota=300000 if relay or load_stage or SERVICE_GIB == 3 else 100000)
    tree = ServiceTree('ollamaservice', **limits)
    sampler = None
    started = time.monotonic()
    try:
        if load_stage:
            from guest_pressure_samples import start_sampler
            sampler = start_sampler()
        tree.start(['/usr/bin/python3', '-B', '/run/guest_ollama_metadata.py', 'verify-and-serve'], env={'HOME': str(home), 'TMPDIR': str(home),
                   'PATH': '/usr/bin:/bin', 'OLLAMA_MODELS': str(models), 'OLLAMA_NO_CLOUD': '1',
                   'OLLAMA_NOPRUNE': '1', 'OLLAMA_HOST': '127.0.0.1:11434', 'OLLAMA_NUM_PARALLEL': '1'},
                   timeout=120 if load_stage or SERVICE_GIB == 3 else 30)
        while True:
            try:
                version = metadata(tree, '/api/version')['version']
                break
            except ConnectionRefusedError:
                time.sleep(.05)
        boot_seconds = time.monotonic() - started
        # The same unprivileged connect in PID 1's original namespace must fail
        # while the inner service is simultaneously responding.
        subprocess.run(['/usr/bin/nsenter', '--target', '1', '--net', '/usr/bin/setpriv',
                        '--reuid=65533', '--regid=65533', '--clear-groups', '--no-new-privs',
                        '/usr/bin/python3', '-Ic', 'import socket; s=socket.socket(); s.settimeout(1); '
                        'raise SystemExit(1 if s.connect_ex(("127.0.0.1",11434)) == 0 else 0)'],
                       check=True, timeout=3)
        subprocess.run(['/usr/bin/setpriv', '--reuid=65534', '--regid=65534', '--clear-groups',
                        '--no-new-privs', '/usr/bin/python3', '-Ic', 'import socket; s=socket.socket(); '
                        's.settimeout(1); raise SystemExit(1 if s.connect_ex(("127.0.0.1",11434)) == 0 else 0)'],
                       check=True, timeout=3)
        emit('access', {'outer_unprivileged_client_denied': True, 'inner_daemon_uid_denied': True,
                        'inner_metadata_ok': True})
        tags = metadata(tree, '/api/tags')['models']
        status = metadata(tree, '/api/status')
        loaded = metadata(tree, '/api/ps')['models']
        if (version != '0.40.16' or len(tags) != 1 or tags[0]['name'] != MODEL
                or status['cloud']['disabled'] is not True or loaded):
            raise ValueError('runtime identity mismatch')
        emit('metadata', {'version': version, 'tag_digest': tags[0]['digest'], 'guard_digest': REGISTRY,
                          'cloud_disabled': True, 'loaded_models': len(loaded), 'limits': limits,
                          'metadata_ready_seconds': boot_seconds})
        if tags[0]['digest'] != REGISTRY:
            raise ValueError('daemon tag differs from guard')
        if load_stage:
            # A separate compiled profile with no virtio socket or host request input.
            # The independent supervisor watches time and kernel counters even on blocked HTTP.
            observer = subprocess.Popen(['/usr/bin/python3', '-B', '-u', '/run/guest_model_load.py', load_stage],
                                        env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL)
            try:
                while observer.poll() is None:
                    tree.check()
                    if tree.stats()['memory_events']['max']:
                        raise RuntimeError('load hit memory cap')
                    time.sleep(.025)
                tree.check()
                if observer.returncode or metadata(tree, '/api/ps')['models']:
                    raise RuntimeError('load qualification incomplete')
            finally:
                if observer.poll() is None:
                    observer.kill()
                    observer.wait(timeout=2)
        if relay:
            # Give the relay its own subreaper so it cannot reap the service's exit status.
            relay_process = subprocess.Popen(['/usr/bin/python3', '-B', '-u', '-c',
                'from guest_cgroup import initialize; from guest_controlled_report import run_relay; '
                f'initialize(); run_relay(live_metadata=True, listener_fd={listener.fileno()}, reasoning={reasoning})'],
                cwd='/run', env={'PATH': '/usr/bin:/bin'}, pass_fds=(listener.fileno(),))
            listener.close()
            try:
                while relay_process.poll() is None:
                    tree.check()
                    time.sleep(.025)
                if relay_process.returncode != 0:
                    raise RuntimeError('guest relay failed')
            finally:
                if relay_process.poll() is None:
                    relay_process.kill()
                    relay_process.wait(timeout=2)
            if metadata(tree, '/api/ps')['models']:
                raise RuntimeError('unexpected loaded model')
        tree.proc.terminate()
        tree.proc.wait(timeout=3)
    finally:
        if sampler is not None:
            sampler.kill()
        # close() kills the entire service cgroup before reaping guest children.
        cleanup = tree.close()
        emit('daemon_cleanup', cleanup)
        if cleanup['tasks'] or cleanup['populated']:
            raise RuntimeError('daemon shutdown incomplete')


if __name__ == '__main__':
    if sys.argv[1:] != ['verify-and-serve']:
        raise SystemExit('fixed guest operation required')
    verify_blobs_and_serve()

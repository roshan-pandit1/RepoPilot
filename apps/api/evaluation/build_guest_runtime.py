"""Build an ad-hoc signed, offline ARM64/macOS qualification executable in a fresh directory."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent


def build(target, media=None, relay=False, load_stage=None, worker_public_key="", rehearse_worker=False,
          recovery_probe=None, lightweight=False):
    if lightweight and not (recovery_probe or media):
        raise ValueError("lightweight profile requires pinned media or a model-free probe")
    if recovery_probe and (recovery_probe not in ("clean", "pressure") or media or relay or load_stage or worker_public_key or rehearse_worker):
        raise ValueError("recovery probe requires a dedicated model-free guest")
    if worker_public_key and (not relay or load_stage or len(base64.b64decode(worker_public_key, validate=True)) != 32):
        raise ValueError('reasoning requires a dedicated signed relay and a raw Ed25519 public key')
    if rehearse_worker and not worker_public_key:
        raise ValueError('signed rehearsal requires a worker public key')
    target.mkdir(mode=0o700)
    metadata = media is not None
    files = ['guest_cgroup.py', 'guest_resource_checks.py', 'guest_ollama_metadata.py'] if metadata else [
        'guest_cgroup.py', 'guest_controlled_report.py']
    if load_stage:
        if not metadata or relay or load_stage not in ('rehearsal', 'load-only'):
            raise ValueError('load qualification requires dedicated read-only media and no host relay')
        files.extend(['guest_model_load.py', 'guest_pressure_samples.py'])
    if relay:
        if not metadata:
            raise ValueError('runtime media required for the supervised daemon')
        files.append('guest_controlled_report.py')
    commands = ['stty -echo', '/usr/bin/mount -t proc proc /proc && /usr/bin/mount -t sysfs sys /sys'
                ' && /usr/bin/mount -t tmpfs -o size=32m,nosuid,nodev tmpfs /run'
                ' && /usr/bin/mount -t cgroup2 none /sys/fs/cgroup || /sbin/poweroff -ff']
    if recovery_probe:
        files = ['guest_cgroup.py', 'guest_pressure_samples.py']
    programs = {name: (HERE / name).read_bytes() for name in files}
    programs['report_profiles.py'] = (HERE.parent / 'app/core/report_profiles.py').read_bytes()
    selection = 'LIGHTWEIGHT' if lightweight else 'STANDARD'
    programs['guest_profile.py'] = (f'from report_profiles import {selection} as PROFILE\n'
                                    f'SERVICE_GIB = {3 if lightweight else 6}\n').encode()
    if recovery_probe and lightweight:
        programs['guest_resource_checks.py'] = (HERE / 'guest_resource_checks.py').read_bytes()
    for name, content in programs.items():
        encoded = base64.b64encode(content).decode()
        # Each console input line must fit the Linux terminal's canonical line limit.
        commands.append("base64 -d > /run/" + name + " <<'RP_FILE'")
        commands.extend(encoded[i:i+160] for i in range(0, len(encoded), 160))
        commands.append('RP_FILE')
    if metadata:
        commands.append('mount -t udf -o ro,nosuid,nodev,uid=65534,gid=65534,umask=022 /dev/vdb /mnt'
                        ' || /sbin/poweroff -ff')
        main = ('from guest_resource_checks import check_cgroups; check_cgroups(); '
                'from guest_ollama_metadata import run; run()')
        if load_stage:
            main = ('from guest_cgroup import initialize; initialize(); '
                    f'from guest_ollama_metadata import run; run(load_stage={load_stage!r})')
        if relay:
            main = ('from guest_cgroup import initialize; initialize(); '
                    f'from guest_ollama_metadata import run; run(relay=True, reasoning={bool(worker_public_key) and not rehearse_worker})')
    elif recovery_probe:
        main = f'from guest_pressure_samples import controlled_probe; controlled_probe(lightweight={lightweight})'
    else:
        main = 'from guest_controlled_report import run; run()'
    commands.extend(["cd /run && /usr/bin/python3 -B -u - <<'RP_PROGRAM'", 'import traceback', 'try:',
                     '    ' + main, "    print('RP_GUEST_COMPLETE', flush=True)", 'except BaseException as error:',
                     "    print('RP_ERROR ' + type(error).__name__ + ' ' + str(error)[:240],flush=True)",
                     "    traceback.print_exc(); raise SystemExit(1)", 'RP_PROGRAM',
                     '/sbin/poweroff -ff'])
    digest = ''
    if metadata:
        with media.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        expected = ('109434801cea9d8bab720aefe82f5bec6b6660e8af2b5558cbc99ad681ae6503' if lightweight else
                    'cfa09d13ffe249b2bbb3185d75fc51807b781cf28597e66a5a1a4904001d507e')
        if digest != expected:
            raise ValueError('qualification requires the verified read-only media')
    generated = target / 'Bootstrap.swift'
    generated.write_text('let isMetadataBuild = ' + str(metadata).lower()
                         + '\nlet isLoadQualification = ' + str(bool(load_stage)).lower()
                         + '\nlet modelCapableBuild = ' + str(bool(worker_public_key) and not rehearse_worker).lower()
                         + '\nlet lightweightProfile = ' + str(lightweight).lower()
                         + '\nlet genuineLoadBuild = ' + str(load_stage == 'load-only').lower()
                         + '\nlet recoveryProbe = ' + json.dumps(recovery_probe or '')
                         + '\nlet workerPublicKey = ' + json.dumps(worker_public_key)
                         + '\nlet useRelay = ' + str(relay or (not metadata and not recovery_probe)).lower()
                         + '\nlet metadataMediaDigest = "' + digest + '"\nlet guestBootstrap = '
                         + json.dumps('\n'.join(commands) + '\n') + '\n')
    binary = target / 'guest-runtime'
    subprocess.run(['swiftc', '-module-cache-path', str(target.parent/'swift-cache'), str(HERE/'GuestRuntime.swift'),
                    str(generated), '-o', str(binary)], check=True)
    subprocess.run(['codesign', '--force', '--sign', '-', '--options', 'runtime', '--identifier', 'org.repopilot.guest', '--entitlements',
                    str(HERE/'phase4a8_virtualization.entitlements'), str(binary)], check=True)
    subprocess.run(['codesign', '--verify', '--strict', str(binary)], check=True)
    print(hashlib.sha256(binary.read_bytes()).hexdigest(), binary, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', type=Path)
    parser.add_argument('--metadata-media', type=Path)
    parser.add_argument('--daemon-relay', action='store_true')
    parser.add_argument('--load-stage', choices=['rehearsal', 'load-only'],
                        help='dedicated no-relay executable; the load-only binary requires separate execution approval')
    parser.add_argument('--worker-public-key', default='', help='enroll a separately approved reasoning worker (base64 Ed25519 public key)')
    parser.add_argument('--rehearse-worker', action='store_true', help='sign the worker challenge but respond with a controlled chat fixture')
    parser.add_argument('--recovery-probe', choices=['clean', 'pressure'],
                        help='2 GiB offline controlled workload without model media or a relay')
    parser.add_argument('--lightweight', action='store_true', help='enroll only the pinned publisher 1.5B media')
    args = parser.parse_args()
    build(args.target, args.metadata_media, args.daemon_relay, args.load_stage, args.worker_public_key, args.rehearse_worker,
          args.recovery_probe, args.lightweight)

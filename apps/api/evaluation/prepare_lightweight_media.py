"""Assemble a private Ollama store for the one approved publisher GGUF, without inference."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil

REVISION = 'f86cb2c1fa58255f8052cc32aeede1b7482d4361'
FILENAME = 'qwen2.5-coder-1.5b-instruct-q4_k_m.gguf'
WEIGHTS = 'cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046'
WEIGHT_BYTES = 1117320768
TEMPLATE = '1e65450c30670713aa47fe23e8b9662bdf4065e81cc8e3cbfaa98924fcc0d320'
SYSTEM = '66b9ea09bd5b7099cbb4fc820f31b575c0366fa439b08245566692c6784e281e'
LICENSE = '832dd9e00a68dd83b3c3fb9f5588dad7dcf337a0db50f7d9483f310cd292e92e'
MANIFEST = 'application/vnd.docker.distribution.manifest.v2+json'


def encoded(obj):
    return json.dumps(obj, separators=(',', ':'), sort_keys=True).encode()


def descriptor(kind, digest, size):
    return {'mediaType': kind, 'digest': 'sha256:' + digest, 'size': size}


def prepare(destination, publisher, retained):
    # Use a fresh private directory. The caller separately verifies the retained CPU runtime.
    destination.mkdir(mode=0o700)
    store = destination / 'models'
    blobs = store / 'blobs'
    blobs.mkdir(parents=True)
    layers = []
    old_blobs = retained / 'models' / 'blobs'
    for kind, path, expected, size in (
        ('model', publisher / FILENAME, WEIGHTS, WEIGHT_BYTES),
        ('system', old_blobs / ('sha256-' + SYSTEM), SYSTEM, 68),
        ('template', old_blobs / ('sha256-' + TEMPLATE), TEMPLATE, 1615),
        ('license', publisher / 'LICENSE', LICENSE, 11343),
    ):
        target = blobs / ('sha256-' + expected)
        with path.open('rb') as src, target.open('xb') as dst:
            shutil.copyfileobj(src, dst, length=1 << 20)
        with target.open('rb') as src:
            if target.stat().st_size != size or hashlib.file_digest(src, 'sha256').hexdigest() != expected:
                raise ValueError('incorrect ' + kind + ' bytes')
        layers.append(descriptor('application/vnd.ollama.image.' + kind, expected, size))

    def save(kind, obj):
        data = encoded(obj)
        digest = hashlib.sha256(data).hexdigest()
        (blobs / ('sha256-' + digest)).write_bytes(data)
        return descriptor(kind, digest, len(data))

    config = save('application/vnd.docker.container.image.v1+json', {
        'architecture': 'arm64', 'os': 'linux', 'model_format': 'gguf', 'model_family': 'qwen2',
        'model_families': ['qwen2'], 'model_type': '1.5B', 'file_type': 'Q4_K_M',
        'rootfs': {'type': 'layers', 'diff_ids': [row['digest'] for row in layers]}})
    registry = {'schemaVersion': 2, 'mediaType': MANIFEST, 'config': config, 'layers': layers}
    entry = save(MANIFEST, registry)
    local = encoded({**registry, 'layers': [*layers, entry]})
    tag = store / 'manifests/registry.ollama.ai/library/qwen2.5-coder/1.5b'
    tag.parent.mkdir(parents=True)
    tag.write_bytes(local)
    return {'model': 'qwen2.5-coder:1.5b', 'registry_sha256': entry['digest'].removeprefix('sha256:'),
            'local_sha256': hashlib.sha256(local).hexdigest(), 'blob_sha256': WEIGHTS}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('destination', 'publisher', 'retained'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.destination, args.publisher, args.retained)))

"""Offline macOS capture using a fresh, private PostgreSQL cluster.

No existing database is accepted. PostgreSQL and pytest run as the current
user; the capture process has an OS network rule permitting its database port
only. The cluster and evidence are retained after its server is stopped.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[3]
API = REPO / 'apps/api'
PRODUCTION_FILES = ['apps/api/app/modules/investigation/query_builder.py',
    'apps/api/app/modules/investigation/retrieval.py', 'apps/api/app/modules/investigation/ranking.py',
    'apps/api/app/modules/ingestion/keyword_search.py', 'apps/api/app/modules/ingestion/code_chunking.py']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifact-parent', type=Path, required=True)
    parser.add_argument('--postgres-bin', type=Path, required=True)
    experiment = parser.add_mutually_exclusive_group()
    experiment.add_argument('--experimental-phase3b', action='store_true',
                            help='capture paired Phase 3B development variants')
    experiment.add_argument('--experimental-phase3c', action='store_true',
                            help='repeat and counterbalance the lexical comparison')
    args = parser.parse_args()
    if sys.platform != 'darwin' or not Path('/usr/bin/sandbox-exec').is_file():
        raise SystemExit('This capture requires the verified macOS network restriction.')
    parent = args.artifact_parent.resolve(strict=True)
    pg = args.postgres_bin.resolve(strict=True)
    if (not parent.is_dir() or parent.is_relative_to(REPO)
            or not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(parent))):
        raise SystemExit('Artifact parent must be outside the checkout with a shell-safe path.')
    if any(not (pg / name).is_file() or not os.access(pg / name, os.X_OK)
           for name in ('initdb', 'pg_ctl', 'psql', 'createdb')):
        raise SystemExit('PostgreSQL tools are missing from the specified directory.')
    clean = subprocess.run(['git', 'diff', '--quiet', 'HEAD', '--', *PRODUCTION_FILES], cwd=REPO,
                           env={'PATH': os.defpath, 'HOME': str(parent), 'GIT_NO_LAZY_FETCH': '1'}, check=False)
    if clean.returncode != 0:
        raise SystemExit('Production retrieval source differs from its recorded Git commit.')
    root = Path(tempfile.mkdtemp(prefix='repopilot-phase3a-', dir=parent))
    root.chmod(0o700)
    print('Private evidence directory:', root, flush=True)
    data, sock = root / 'pg', root / 'socket'
    sock.mkdir(mode=0o700)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    if port == 5432 or port <= 1024:
        raise SystemExit('Could not allocate a non-default local test port.')
    password = secrets.token_hex(24)
    db = 'repopilot_phase3a_' + secrets.token_hex(8)
    pwfile = root / 'pwfile'
    pwfile.write_text(password, encoding='ascii')
    pwfile.chmod(0o600)
    started = False
    try:
        subprocess.run([str(pg / 'initdb'), '-D', str(data), '-U', 'repopilot_fixture',
                        '--auth-local=trust', '--auth-host=scram-sha-256',
                        '--pwfile=' + str(pwfile), '--no-instructions'],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run([str(pg / 'pg_ctl'), '-D', str(data), '-l', str(root / 'postgres.log'),
                        '-o', f"-c listen_addresses=127.0.0.1 -c unix_socket_directories='{sock}' -c port={port}",
                        '-w', 'start'], check=True, stdout=subprocess.DEVNULL)
        started = True
        pgenv = {'PATH': os.defpath, 'PGHOST': str(sock), 'PGPORT': str(port),
                 'PGUSER': 'repopilot_fixture', 'PGDATABASE': 'postgres'}
        identity = subprocess.check_output([str(pg / 'psql'), '-At', '-c',
            "select current_user,current_database(),current_setting('data_directory')"], env=pgenv, text=True).strip()
        if identity != f'repopilot_fixture|postgres|{data}':
            raise RuntimeError('Unexpected PostgreSQL identity')
        subprocess.run([str(pg / 'createdb'), db], env=pgenv, check=True)
        subprocess.run([str(pg / 'psql'), '-c',
                        f"COMMENT ON DATABASE {db} IS 'repopilot-phase3a-disposable-v1'"],
                       env=pgenv, check=True, stdout=subprocess.DEVNULL)
        url = f'postgresql+psycopg://repopilot_fixture:{password}@127.0.0.1:{port}/{db}'
        env = {'PATH': '/usr/bin:/bin:/opt/homebrew/bin', 'HOME': str(root), 'TMPDIR': str(root),
               'APP_ENV': 'test', 'TEST_DATABASE_URL': url, 'RP_PHASE3A_DATABASE_URL': url,
               'RP_PHASE3A_CAPTURE': '1', 'RP_PHASE3A_OUTPUT': str(root / 'ranked-output.json'),
               'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONPATH': str(API), 'GIT_NO_LAZY_FETCH': '1',
               'GIT_ALLOW_PROTOCOL': '', 'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_NOSYSTEM': '1',
               'GIT_CONFIG_GLOBAL': '/dev/null', 'INVESTIGATION_REAL_ENABLED': 'false',
               'PATCH_LOCAL_MODEL_ENABLED': 'false'}
        profile = ('(version 1)(allow default)(deny network-outbound)'
                   f'(allow network-outbound (remote ip "localhost:{port}"))')
        with (root / 'pytest.log').open('x', encoding='utf-8') as output:
            test_file = ('tests/test_phase3b_capture_pg.py' if args.experimental_phase3b else
                         'tests/test_phase3c_counterbalanced_pg.py' if args.experimental_phase3c else
                         'tests/test_phase3a_capture_pg.py')
            result = subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, sys.executable, '-m', 'pytest',
                '-q', '-p', 'no:cacheprovider', test_file], env=env, cwd=API,
                stdout=output, stderr=subprocess.STDOUT, timeout=900, check=False)
        if result.returncode:
            raise SystemExit(f'Capture failed; inspect private log {root / "pytest.log"}')
        if not args.experimental_phase3b and not args.experimental_phase3c:
            subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, sys.executable, '-m',
                            'evaluation.phase3a_report', str(root / 'ranked-output.json'),
                            str(root / 'baseline-report.json')], env=env, cwd=API, check=True, timeout=30)
        print('Capture completed against a new marked database; no external network permitted.')
    finally:
        if started:
            subprocess.run([str(pg / 'pg_ctl'), '-D', str(data), '-m', 'fast', '-w', 'stop'],
                           check=True, stdout=subprocess.DEVNULL)
        print('Owned PostgreSQL stopped; private data and evidence retained.')


if __name__ == '__main__':
    main()

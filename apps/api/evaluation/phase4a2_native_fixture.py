"""Native, synthetic-only source for the controlled local-report qualification.

The 40-character commit is a fixture placeholder, not a Git object or GitHub data.
This module is only for marked, disposable services and must not load customer data.
"""
from __future__ import annotations

import errno
import hashlib
import json
from pathlib import Path
import re
import socket
from urllib.parse import urlsplit

from evaluation.phase1f_fixture import FixtureGitHub
from app.modules.github.client import GitHubFailure

ROOT = Path(__file__).resolve().parent / 'fixtures/local-report-v1'
REPO = 'synthetic/report-fixture'
COMMIT = 'a' * 40  # Explicitly a placeholder; do not represent it as Git provenance.
FILES = {
    'src/tasks.py': ('106d59994819768cbe361f65766be4ac2e4d28af2700b51f609eeffbf722b49c', 141),
    'src/other.py': ('e14cdc08260c73255647628ee80c47f1733fe15baaa9627c2afc5dae0aa8e695', 60),
}


def require(value):
    if not value:
        raise RuntimeError('phase4a2_native_fixture_environment_rejected')


def guard(env):
    """Refuse unmarked services, real providers and processes without the local network fence."""
    from sqlalchemy.engine import make_url
    import psycopg
    from redis import Redis

    try:
        marker = env.get('RP_PHASE4A2_MARKER', '')
        suffix = env.get('RP_PHASE4A2_RUN', '')
        db = make_url(env.get('DATABASE_URL', ''))
        broker = urlsplit(env.get('REDIS_URL', ''))
        require(re.fullmatch(r'[a-f0-9]{64}', marker) and re.fullmatch(r'[a-f0-9]{16}', suffix))
        require(env.get('APP_ENV') == 'test' and env.get('RP_PHASE4A2_SYNTHETIC') == '1')
        require(env.get('INVESTIGATION_PROVIDER') == 'mock'
                and env.get('INVESTIGATION_CONTROLLED_LOCAL_ENABLED') == 'true'
                and env.get('INVESTIGATION_REAL_ENABLED') == 'false'
                and env.get('INVESTIGATION_PAID_BACKGROUND_ENABLED') == 'false'
                and env.get('INVESTIGATION_COUNT_EXTERNAL_ENABLED') == 'false'
                and env.get('PATCH_LOCAL_MODEL_ENABLED') == 'false'
                and env.get('EMBEDDING_PROVIDER') == 'disabled')
        require(not any(env.get(name) for name in ('OPENAI_API_KEY', 'INVESTIGATION_OPENAI_API_KEY',
                                                    'EMBEDDING_API_KEY', 'OLLAMA_HOST')))
        require(db.drivername == 'postgresql+psycopg' and db.host == '127.0.0.1'
                and db.port not in (None, 5432) and db.username == 'p4a2_fixture' and bool(db.password)
                and db.database == 'repopilot_p4a2_' + suffix and not db.query)
        require(broker.scheme == 'redis' and broker.hostname == '127.0.0.1'
                and broker.port not in (None, 6379, db.port) and bool(broker.password)
                and broker.path == '/0' and not broker.query and not broker.fragment)
        # The launcher grants outbound access only to these two ephemeral ports.
        # Confirm that another loopback port is denied before opening either target.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            require(sock.connect_ex(('127.0.0.1', 9)) in (errno.EPERM, errno.EACCES))
        with psycopg.connect(host=db.host, port=db.port, user=db.username, password=db.password,
                             dbname=db.database, connect_timeout=2) as connection:
            row = connection.execute("SELECT current_database(), current_user, "
                "shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname=current_database()").fetchone()
        require(row == (db.database, 'p4a2_fixture', 'phase4a2:' + marker))
        redis = Redis.from_url(env['REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)
        try:
            require(redis.get('phase4a2:marker') == marker.encode('ascii'))
        finally:
            redis.close()
    except Exception:
        raise RuntimeError('phase4a2_native_fixture_environment_rejected') from None


def _blob_id(raw):
    return hashlib.sha1(b'blob ' + str(len(raw)).encode('ascii') + b'\0' + raw).hexdigest()


class ReportFixtureGitHub(FixtureGitHub):
    """Only the two test identities, fixed public repository and issue #5 exist."""

    def __init__(self):
        manifest = (ROOT / 'manifest.json').read_bytes()
        require(hashlib.sha256(manifest).hexdigest() == 'b8fb78579d066973464c13044a7d97dac9d9a6b44bac6fd4ada0f1d4c0e17caf')
        require(json.loads(manifest)['commit_identity'] == COMMIT)
        self.sources = {}
        for path, (digest, length) in FILES.items():
            raw = (ROOT / path).read_bytes()
            require(len(raw) == length and hashlib.sha256(raw).hexdigest() == digest)
            self.sources[path] = raw

    def repositories(self, token, installation):
        user = self._user(token)
        if installation != (901 if user == 77 else 903):
            raise GitHubFailure('phase4a2_installation_denied')
        return [{'id': 902, 'full_name': REPO, 'private': False}] if user == 77 else []

    def _repo(self, token, repo):
        if self._user(token) != 77 or repo != REPO:
            raise GitHubFailure('phase4a2_repository_denied')

    def issue(self, token, repo, number):
        self._repo(token, repo)
        if number != 5:
            raise GitHubFailure('phase4a2_issue_unknown')
        return {'id': 990, 'number': 5, 'title': 'process_sync fails',
                'body': 'The named function is involved.', 'state': 'open',
                'created_at': '2024-01-01T00:00:00Z', 'updated_at': '2024-01-01T00:00:00Z',
                'comments': 0, 'labels': []}

    def issues(self, token, repo):
        return [self.issue(token, repo, 5)]

    def repository(self, token, repo):
        self._repo(token, repo)
        return {'id': 902, 'full_name': REPO, 'private': False, 'default_branch': 'main'}

    def commit(self, token, repo, branch):
        self._repo(token, repo)
        if branch not in ('main', COMMIT):
            raise GitHubFailure('phase4a2_commit_unknown')
        return {'sha': COMMIT}

    def tree(self, token, repo, commit):
        self._repo(token, repo)
        if commit != COMMIT:
            raise GitHubFailure('phase4a2_tree_unknown')
        return {'truncated': False, 'tree': [{'path': path, 'type': 'blob', 'mode': '100644',
            'sha': _blob_id(raw), 'size': len(raw)} for path, raw in sorted(self.sources.items())]}

    def blob(self, token, repo, sha, size):
        self._repo(token, repo)
        matches = [raw for raw in self.sources.values() if _blob_id(raw) == sha and len(raw) == size]
        if len(matches) != 1 or type(size) is not int:
            raise GitHubFailure('phase4a2_blob_unknown')
        return matches[0]

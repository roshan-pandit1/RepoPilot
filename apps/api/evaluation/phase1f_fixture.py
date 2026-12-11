"""Explicit test-only synthetic GitHub data; never performs network I/O."""
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from app.modules.github.client import GitHubFailure

REPO = 'fixture-user/fixture-repository'
PROGRESS_REPO = 'fixture-user/progress-repository'
COMMIT = 'e14828d146dcc8debd0509628d1d74abed04b9ac'
BLOB = '2e6225e8fc5f32b4cece94b21ac334e97579490d'
SHA256 = '4756f800203b8c199cde283db72004a043f685a718c29a783f51dd8f5663a1d9'
PATH = 'src/ledger.py'
STAMP = '2024-01-01T00:00:00Z'


def guard(env):
    """Reject defaults/production and non-qualification database or broker targets."""
    db, redis = urlsplit(env.get('DATABASE_URL', '')), urlsplit(env.get('REDIS_URL', ''))
    common = (env.get('APP_ENV') == 'test' and env.get('RP_PHASE1F_SYNTHETIC') == '1'
            and db.scheme == 'postgresql+psycopg' and db.hostname == 'postgres'
            and redis.scheme == 'redis'
            and redis.hostname == 'redis' and redis.path == '/0'
            and env.get('INVESTIGATION_PROVIDER') == 'mock'
            and env.get('INVESTIGATION_REAL_ENABLED') == 'false'
            and env.get('PATCH_LOCAL_MODEL_ENABLED') == 'false')
    if common and env.get('RP_PHASE1F_PROJECT') == 'repopilot-p1b-pvrwr70k' and db.path == '/repopilot_p1b':
        return
    project = env.get('RP_PHASE1F_PROJECT', '')
    match = re.fullmatch(r'repopilot-p2d-fs-([a-f0-9]{16})', project)
    marker = env.get('RP_PHASE2D_MARKER', '')
    if not (common and match and db.path == '/repopilot_p2d_fs_' + match.group(1)
            and db.username == 'p2d_fixture' and db.password and not db.query and not db.fragment
            and not redis.query and not redis.fragment and re.fullmatch(r'[a-f0-9]{64}', marker)
            and env.get('INVESTIGATION_PAID_BACKGROUND_ENABLED') == 'false'
            and env.get('INVESTIGATION_COUNT_EXTERNAL_ENABLED') == 'false'
            and env.get('PATCH_PROPOSALS_ENABLED') == 'false'
            and env.get('EMBEDDING_PROVIDER') == 'disabled'):
        raise RuntimeError('phase1f_fixture_environment_rejected')
    # This separate opt-in target must identify the exact disposable DB and
    # broker before either application process can use the synthetic client.
    try:
        import psycopg
        from redis import Redis
        with psycopg.connect(host=db.hostname, port=db.port or 5432, user=db.username,
                             password=db.password, dbname=db.path[1:], connect_timeout=2) as conn:
            row = conn.execute("SELECT current_database(), current_user, "
                "shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname=current_database()").fetchone()
        if row != (db.path[1:], 'p2d_fixture', 'phase2d-fullstack:' + marker):
            raise ValueError('database marker mismatch')
        broker = Redis.from_url(env['REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)
        try:
            if broker.get('phase2d:marker') != marker.encode('ascii'):
                raise ValueError('broker marker mismatch')
        finally:
            broker.close()
    except Exception:
        raise RuntimeError('phase1f_fixture_environment_rejected') from None


def require_local_http(host):
    if host not in ('127.0.0.1', 'localhost', 'api', 'web'):
        raise RuntimeError('phase1f_external_http_blocked')


def _oid(kind, raw):
    return hashlib.sha1(kind.encode() + b' ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()


def verify_fixture(directory):
    root = Path(directory)
    meta = json.loads((root / 'fixture-manifest.json').read_bytes())
    raw = (root / 'synthetic-source' / PATH).read_bytes()
    commit_raw = (root / 'synthetic-commit-object.txt').read_bytes()
    blob = _oid('blob', raw)
    tree = _oid('tree', b'100644 ledger.py\0' + bytes.fromhex(blob))
    root_tree = _oid('tree', b'40000 src\0' + bytes.fromhex(tree))
    expected_first_line = b'tree ' + root_tree.encode() + b'\n'
    if not (len(raw) == 57 and hashlib.sha256(raw).hexdigest() == SHA256
            and blob == BLOB and _oid('commit', commit_raw) == COMMIT
            and commit_raw.startswith(expected_first_line)
            and meta['commit_git_object_sha1'] == COMMIT
            and meta['src_tree_git_object_sha1'] == tree
            and meta['root_tree_git_object_sha1'] == root_tree
            and len(meta['files']) == 1 and meta['files'][0]['path'] == PATH
            and meta['files'][0]['git_blob_sha1'] == blob
            and meta['files'][0]['sha256'] == SHA256 and meta['files'][0]['bytes'] == 57):
        raise RuntimeError('phase1f_fixture_integrity_failure')
    return raw


class FixtureGitHub:
    """Only two known users and one public synthetic repository are recognized."""
    def __init__(self, directory):
        self.raw = verify_fixture(directory)

    @staticmethod
    def _user(token):
        if token not in ('phase1f-a', 'phase1f-b'):
            raise GitHubFailure('phase1f_unknown_identity')
        return 77 if token == 'phase1f-a' else 78

    def exchange_code(self, code, verifier):
        if code not in ('phase1f-code-a', 'phase1f-code-b') or not isinstance(verifier, str) or len(verifier) < 43:
            raise GitHubFailure('phase1f_invalid_oauth')
        return {'access_token': 'phase1f-a' if code.endswith('-a') else 'phase1f-b', 'expires_in': 3600}

    def current_user(self, token):
        user = self._user(token)
        return {'id': user, 'login': 'fixture-user' if user == 77 else 'fixture-other'}

    def installations(self, token):
        user = self._user(token)
        return [{'id': 901 if user == 77 else 903, 'app_id': 123,
                 'account': {'id': user, 'type': 'User', 'login': self.current_user(token)['login']},
                 'suspended_at': None, 'permissions': {'contents': 'read', 'pull_requests': 'read'}}]

    def repositories(self, token, installation):
        user = self._user(token)
        if installation != (901 if user == 77 else 903):
            raise GitHubFailure('phase1f_unknown_installation')
        return ([{'id': 902, 'full_name': REPO, 'private': False},
                 {'id': 904, 'full_name': PROGRESS_REPO, 'private': False}] if user == 77 else [])

    def _repo(self, token, repo):
        if self._user(token) != 77 or repo not in (REPO, PROGRESS_REPO):
            raise GitHubFailure('phase1f_repository_denied')

    def issue(self, token, repo, number):
        self._repo(token, repo)
        if number not in (1, 2, 3):
            raise GitHubFailure('phase1f_issue_unknown')
        return {'id': 989 + number, 'number': number, 'title': 'calculate_total omits the last price',
                'body': 'calculate_total returns an incorrect total because it excludes the last price.',
                'state': 'open', 'created_at': STAMP, 'updated_at': STAMP, 'comments': 0, 'labels': []}

    def issues(self, token, repo):
        self._repo(token, repo)
        return [] if repo == PROGRESS_REPO else [self.issue(token, repo, 1)]

    def issue_comments(self, token, repo, number, count):
        self.issue(token, repo, number)
        return []

    def repository(self, token, repo):
        self._repo(token, repo)
        return {'id': 902 if repo == REPO else 904, 'full_name': repo,
                'private': False, 'default_branch': 'main'}

    def commit(self, token, repo, branch):
        self._repo(token, repo)
        if branch not in ('main', COMMIT):
            raise GitHubFailure('phase1f_commit_unknown')
        return {'sha': COMMIT}

    def tree(self, token, repo, commit):
        self._repo(token, repo)
        if commit != COMMIT:
            raise GitHubFailure('phase1f_tree_unknown')
        return {'truncated': False, 'tree': [{'path': PATH, 'type': 'blob', 'mode': '100644',
                                               'sha': BLOB, 'size': len(self.raw)}]}

    def blob(self, token, repo, sha, size):
        self._repo(token, repo)
        if sha != BLOB or type(size) is not int or size != len(self.raw):
            raise GitHubFailure('phase1f_blob_unknown')
        return self.raw

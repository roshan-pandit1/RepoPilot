"""Opt-in qualification process. Never import this module in production."""
import os

from evaluation.phase1f_fixture import FixtureGitHub, guard, require_local_http

guard(os.environ)

# Imports and injection happen only after the strict test-target guard.
import httpx  # noqa: E402
import app.modules.github.client as client_module  # noqa: E402
import app.modules.github.source_client as source_module  # noqa: E402
import app.modules.investigation.report_worker as report_worker  # noqa: E402
from app.main import app  # noqa: E402
from app.workers.tasks import celery as celery  # noqa: E402

fixture = FixtureGitHub('/phase1e-fixture')
original_dependency = client_module.get_github_client
app.dependency_overrides[original_dependency] = lambda: fixture
client_module.get_github_client = lambda: fixture
report_worker.get_github_client = lambda: fixture


class SourceFixture:
    def __init__(self, *args, **kwargs):
        pass

    def repository(self, *args, **kwargs):
        return fixture.repository(*args, **kwargs)

    def commit(self, *args, **kwargs):
        return fixture.commit(*args, **kwargs)

    def tree(self, *args, **kwargs):
        return fixture.tree(*args, **kwargs)

    def blob(self, *args, **kwargs):
        return fixture.blob(*args, **kwargs)


source_module.GitHubSourceClient = SourceFixture

# Scope the deny guard to this explicit test process only; it is not an OS sandbox.
_original_http = httpx.HTTPTransport.handle_request


def _deny_external_http(self, request):
    require_local_http(request.url.host)
    return _original_http(self, request)


httpx.HTTPTransport.handle_request = _deny_external_http

if __name__ == '__main__':
    from app.workers.dispatcher import main
    main()

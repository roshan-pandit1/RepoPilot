"""Test-only native API, Celery, and dispatcher bootstrap with fixed synthetic GitHub."""
import os

from evaluation.phase4a2_native_fixture import ReportFixtureGitHub, guard

# No application process is imported until the marked targets and network fence pass.
guard(os.environ)

import app.modules.github.client as client_module  # noqa: E402
import app.modules.github.source_client as source_module  # noqa: E402
import app.modules.investigation.report_worker as report_worker  # noqa: E402
from app.main import app  # noqa: E402
from app.workers.tasks import celery as celery  # noqa: E402

fixture = ReportFixtureGitHub()
scenario = os.environ.get('RP_PHASE4A2_CONTROLLED_SCENARIO', 'success')
if scenario not in ('success', 'error-response', 'malformed-response'):
    raise RuntimeError('phase4a2_unknown_controlled_scenario')
if scenario in ('error-response', 'malformed-response'):
    # This test-only bootstrap can inject a controlled provider error. The app
    # still calls the real worker and validation path; no external socket exists.
    import json  # noqa: E402
    import httpx  # noqa: E402
    import app.modules.investigation.controlled_report as controlled_report  # noqa: E402

    original_controlled_response = controlled_report._controlled_response

    def controlled_error(request):
        response = original_controlled_response(request)
        if request.url.path != '/api/chat':
            return response
        body = json.loads(response.content)
        if scenario == 'error-response':
            body['error'] = 'synthetic-provider-error'
        else:
            body['message']['content'] = '{invalid json'
        return httpx.Response(200, json=body)

    controlled_report._controlled_response = controlled_error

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

if __name__ == '__main__':
    from app.workers.dispatcher import main
    main()

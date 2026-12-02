"""The native full-stack adapter accepts only its explicit synthetic fixture."""
import pytest

from app.modules.github.client import GitHubFailure
from evaluation.phase4a2_native_fixture import COMMIT, REPO, ReportFixtureGitHub, guard


def test_fixture_never_accepts_unknown_identity_repository_or_commit():
    fixture = ReportFixtureGitHub()
    assert fixture.repository('phase1f-a', REPO)['id'] == 902
    assert fixture.commit('phase1f-a', REPO, 'main')['sha'] == COMMIT
    assert len(fixture.tree('phase1f-a', REPO, COMMIT)['tree']) == 2
    for token, repo in [('unknown', REPO), ('phase1f-b', REPO), ('phase1f-a', 'unrelated/private')]:
        with pytest.raises(GitHubFailure):
            fixture.repository(token, repo)
    with pytest.raises(GitHubFailure):
        fixture.tree('phase1f-a', REPO, '0' * 40)
    with pytest.raises(GitHubFailure):
        fixture.blob('phase1f-a', REPO, '0' * 40, 1)


@pytest.mark.parametrize('environment', [{}, {'APP_ENV': 'production', 'RP_PHASE4A2_SYNTHETIC': '1'},
                                         {'APP_ENV': 'test', 'RP_PHASE4A2_SYNTHETIC': '1'}])
def test_fixture_guard_rejects_incomplete_or_production_configuration(environment):
    with pytest.raises(RuntimeError, match='phase4a2_native_fixture_environment_rejected'):
        guard(environment)

"""Deterministic checks for the opt-in fixed synthetic isolation canary."""
from dataclasses import replace
import errno
from types import SimpleNamespace

import pytest

from evaluation import phase4a3_isolation_probe as probe


@pytest.mark.parametrize('port', [True, 0, 1024, 65536, '12345', 1.5])
def test_profile_rejects_invalid_ports(port):
    with pytest.raises(ValueError, match='invalid_canary_port'):
        probe.sandbox_profile(port)


def test_only_matching_fixed_loopback_listener_is_granted():
    profile = probe.sandbox_profile(42341)
    assert '(deny network-outbound)' in profile
    assert '(deny network-bind)' in profile
    assert '(deny process-fork)' in profile
    assert '(allow network-bind (local ip "localhost:42341"))' in profile


def good_result():
    return probe.ProbeResult(True, errno.EPERM, errno.EACCES, errno.EPERM, 1000, 0.1, 0)


@pytest.mark.parametrize('changes', [
    {'allowed_loopback_listener': False}, {'allowed_loopback_listener': 1},
    {'other_loopback_connect_errno': errno.ECONNREFUSED}, {'other_loopback_connect_errno': True},
    {'other_loopback_bind_errno': errno.EADDRINUSE}, {'child_fork_errno': 0}, {'sampled_rss_kib': 0},
    {'sampled_rss_kib': True}, {'wall_seconds': 0}, {'wall_seconds': float('nan')},
    {'wall_seconds': probe.MAX_WALL_SECONDS + 1}, {'child_exit': 1},
])
def test_result_fails_closed_when_restriction_or_monitor_is_unverified(changes):
    probe.validate_result(good_result())
    with pytest.raises(RuntimeError, match='canary_failed_closed'):
        probe.validate_result(replace(good_result(), **changes))


def test_rss_monitor_reports_only_valid_sample(monkeypatch):
    monkeypatch.setattr(probe.subprocess, 'run', lambda *args, **kwargs:
        SimpleNamespace(returncode=0, stdout=' 1234\n'))
    assert probe._sample_rss(123) == 1234
    monkeypatch.setattr(probe.subprocess, 'run', lambda *args, **kwargs:
        SimpleNamespace(returncode=1, stdout=''))
    with pytest.raises(RuntimeError, match='rss_monitor_unavailable'):
        probe._sample_rss(123)


def test_canary_rss_threshold_fails_closed(monkeypatch):
    monkeypatch.setattr(probe, '_sample_rss', lambda _pid: probe.MAX_SAMPLED_RSS_KIB + 1)
    with pytest.raises(RuntimeError, match='sampled_rss_limit_exceeded'):
        probe._check_canary_rss(123)

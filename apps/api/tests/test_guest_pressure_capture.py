"""Model-free checks for the load-qualification diagnostics."""

import json
from pathlib import Path

import pytest

EVALUATION = Path(__file__).resolve().parents[1] / "evaluation"


@pytest.fixture(autouse=True)
def guest_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(EVALUATION))


def test_missing_or_invalid_counter_does_not_erase_other_measurements(tmp_path):
    from guest_pressure_samples import snapshot

    (tmp_path / "memory.current").write_text("13312")
    (tmp_path / "memory.events").write_text("oom 0\noom_kill 0\n")
    (tmp_path / "cpu.stat").write_text("bad")
    row = snapshot(tmp_path)
    assert row["memory.current"] == 13312
    assert row["memory.events"] == {"oom": 0, "oom_kill": 0}
    assert "unavailable" in row["pids.peak"] and "unavailable" in row["cpu.stat"]


def test_congested_console_drops_sample(monkeypatch):
    import guest_pressure_samples as mod

    monkeypatch.setattr(mod.os, "open", lambda *args: 12345)
    monkeypatch.setattr(mod.os, "close", lambda fd: None)

    def congested(fd, data):
        raise BlockingIOError()

    monkeypatch.setattr(mod.os, "write", congested)
    mod.serial("RP_SAMPLE ", {"seq": 7})


def test_interrupted_stream_preserves_last_complete_sample(tmp_path):
    from guest_pressure_samples import snapshot
    from stage_b_capture import summarize

    row = {**snapshot(tmp_path), "seq": 3, "pids.current": 2}
    (tmp_path / "supervisor.log").write_text(
        'host_ns=10 RP_PHASE {"state":"load_requested"}\n'
        + "host_ns=11 RP_SAMPLE " + json.dumps(row) + "\nhost_ns=12 RP_SAMPLE {")
    (tmp_path / "exit.json").write_text('{"returncode":74,"post_processes":[]}')
    result = summarize(tmp_path)
    assert result["max_sampled_tasks"] == 2
    assert result["last_model_phase"]["state"] == "load_requested"
    assert result["last_sample"]["host_ns"] == 11
    assert result["termination"] == "host pressure cutoff"
    assert result["post_processes"] == []
    assert result["valid_guest_samples"] == 1


def test_missing_entire_stream_is_unavailable(tmp_path):
    from stage_b_capture import summarize

    result = summarize(tmp_path)
    assert result["valid_guest_samples"] == 0
    assert all("unavailable" in value for value in result["last_guest_counters"].values())
    assert "unavailable" in result["post_processes"]


@pytest.mark.parametrize(("free", "pressure", "swap", "passes"), [
    (8 << 30, 1, 0, True), ((8 << 30) - 1, 1, 0, False),
    (9 << 30, 2, 0, False), (9 << 30, 1, 1, False),
])
def test_launch_headroom_requires_all_three_conditions(monkeypatch, free, pressure, swap, passes):
    import stage_b_headroom as gate

    readings = iter([{"monotonic_ns": 0, "free_bytes": 9 << 30, "pressure": 1, "swapouts": 0},
                     {"monotonic_ns": 60_000_000_000, "free_bytes": free, "pressure": pressure,
                      "swapouts": swap}])
    monkeypatch.setattr(gate, "reading", lambda: next(readings))
    monkeypatch.setattr(gate.time, "sleep", lambda duration: None)
    assert gate.check() is passes


@pytest.mark.parametrize(("free", "pressure", "swapouts", "passed"), [
    (5 << 30, 1, 7, True), ((5 << 30) - 1, 1, 7, False),
    (6 << 30, 2, 7, False), (6 << 30, 1, 8, False),
])
def test_lightweight_admission_has_its_own_reserve(monkeypatch, free, pressure, swapouts, passed):
    import stage_b_headroom as gate

    rows = iter([dict(monotonic_ns=0, free_bytes=5 << 30, pressure=1, swapouts=7),
                 dict(monotonic_ns=60_000_000_000, free_bytes=free, pressure=pressure, swapouts=swapouts)])
    monkeypatch.setattr(gate, "reading", lambda: next(rows))
    monkeypatch.setattr(gate.time, "sleep", lambda _: None)
    assert gate.check(lightweight=True) is passed


def test_probe_cannot_attach_model_media(tmp_path):
    from build_guest_runtime import build

    with pytest.raises(ValueError, match="model-free"):
        build(tmp_path / "forbidden", media=Path("unused"), recovery_probe="pressure")
    assert not (tmp_path / "forbidden").exists()

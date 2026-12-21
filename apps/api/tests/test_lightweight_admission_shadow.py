import json

import pytest

from evaluation import lightweight_admission_shadow as shadow
from evaluation import stage_b_headroom


GIB = 1 << 30


def vm_stat_text():
    counters = {label: 12 for label in shadow.GAUGES.values()}
    counters.update({"Pages free": 4, "Pages wired down": 6, "Pages occupied by compressor": 9,
                     "Pages stored in compressor": 26, "Swapouts": 5})
    return "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n" + "".join(
        f"{name}: {value}.\n" for name, value in counters.items())


def window(free):
    return [dict(started_ns=i * 10**9, monotonic_ns=i * 10**9 + 1,
                 **{key: (free if key == "free_bytes" else 8 * GIB) for key in shadow.GAUGES},
                 cleaned_queue_bytes=8 * GIB, swapouts=16, pressure=1) for i in range(61)]


def test_vm_stat_units_and_identity():
    row = shadow.parse_vm_stat(vm_stat_text())
    assert (row["free_bytes"], row["wired_bytes"], row["compressed_physical_bytes"]) == (
        4 * 16384, 6 * 16384, 9 * 16384)
    assert row["page_bytes"] == 16384 and row["swapouts"] == 5
    with pytest.raises(KeyError):
        shadow.parse_vm_stat(vm_stat_text().replace("Pages free:", "unknown:"))


def test_overlapping_cache_and_unknown_overhead():
    # Every broad cache gauge, including the cleaned queue, is large in this fixture.
    below = shadow.compare(window(5 * GIB - 1), overhead_upper_bound=0)
    assert below["verified_additional_cache_credit_bytes"] == 0
    assert below["existing_window"] == below["candidate_window"] == "DENY"
    missing = shadow.compare(window(20 * GIB))
    assert missing["existing_window"] == "PASS_WINDOW" and missing["candidate_window"] == "DENY"
    assert missing["host_vm_overhead_upper_bound_bytes"] is None
    assert "host VM overhead bound unavailable" in missing["candidate_reasons"]


def test_guest_reserve_and_overhead_are_additive():
    budget = 5 * GIB + 27
    assert shadow.compare(window(budget), overhead_upper_bound=27)["candidate_window"] == "PASS_WINDOW"
    result = shadow.compare(window(budget - 1), overhead_upper_bound=27)
    assert result["existing_window"] == "PASS_WINDOW" and result["candidate_window"] == "DENY"
    with pytest.raises(ValueError):
        shadow.compare(window(budget), overhead_upper_bound=-1)


@pytest.mark.parametrize(("field", "value", "passes"), [
    ("free_bytes", 5 * GIB, True), ("free_bytes", 5 * GIB - 1, False),
    ("swapouts", 17, False), ("swapouts", 15, False), ("pressure", 2, False),
])
def test_mid_window_decision_matches_enforced_check(monkeypatch, field, value, passes):
    rows = window(6 * GIB)
    rows[30][field] = value
    decisions = shadow.compare(rows, overhead_upper_bound=0)
    samples = iter(rows)
    monkeypatch.setattr(stage_b_headroom, "reading", lambda: next(samples))
    monkeypatch.setattr(stage_b_headroom.time, "sleep", lambda _: None)
    assert stage_b_headroom.check(lightweight=True) is passes
    expected = "PASS_WINDOW" if passes else "DENY"
    assert decisions["existing_window"] == decisions["candidate_window"] == expected


def test_sampler_reads_only_the_documented_counters(monkeypatch):
    def diagnostic(*args):
        return {("/usr/bin/vm_stat",): vm_stat_text(),
                ("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"): "1",
                ("/usr/sbin/sysctl", "-n", "vm.page_cleaned_count"): "3"}[args]

    monkeypatch.setattr(shadow, "read_output", diagnostic)
    row = shadow.sample()
    assert row["cleaned_queue_bytes"] == 3 * 16384 and row["pressure"] == 1
    assert row["monotonic_ns"] >= row["started_ns"]


@pytest.mark.parametrize("fault", ["short", "gap", "error", "missing", "slow", "empty"])
def test_fail_closed_on_incomplete_evidence(fault):
    rows = window(7 * GIB)
    if fault == "short":
        rows.pop()
    elif fault == "gap":
        del rows[10:15]
    elif fault == "error":
        rows[2]["error"] = "TimeoutExpired"
    elif fault == "missing":
        del rows[10]["wired_bytes"]
    elif fault == "slow":
        rows[20]["started_ns"] -= 4 * 10**9
    else:
        rows = []
    decisions = shadow.compare(rows, overhead_upper_bound=0)
    assert decisions["existing_window"] == "UNAVAILABLE"
    assert decisions["candidate_window"] == "DENY"


def test_capture_continues_after_denial_and_preserves_evidence(tmp_path, monkeypatch):
    rows = window(1)
    samples = iter(rows)
    monkeypatch.setattr(shadow, "sample", lambda: next(samples))
    monkeypatch.setattr(shadow.time, "sleep", lambda _: None)
    dest = tmp_path / "shadow"
    shadow.capture(dest)
    assert json.loads((dest / "comparison.json").read_text())["samples"] == 61
    assert [json.loads(line) for line in (dest / "samples.jsonl").read_text().splitlines()] == rows
    with pytest.raises(FileExistsError):
        shadow.capture(dest)

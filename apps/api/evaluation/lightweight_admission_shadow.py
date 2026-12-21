"""Read-only paired observation of macOS memory for the 4 GiB guest. Cannot launch a VM."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import time

GUEST_BYTES = 4 << 30
RESERVE_BYTES = 1 << 30
WINDOW_NS = 60_000_000_000
MAX_GAP_NS = 2_000_000_000
# Counts describe intersecting populations. None identifies a distinct set of
# currently clean, file-backed, unwired pages that the host can immediately reclaim.
CACHE_CREDIT_BYTES = 0
GAUGES = {
    "free_bytes": "Pages free",
    "file_backed_bytes": "File-backed pages",
    "inactive_bytes": "Pages inactive",
    "speculative_bytes": "Pages speculative",
    "purgeable_bytes": "Pages purgeable",
    "wired_bytes": "Pages wired down",
    "compressed_physical_bytes": "Pages occupied by compressor",
}


def parse_vm_stat(raw):
    header = re.search(r"^Mach Virtual Memory Statistics: \(page size of (\d+) bytes\)$", raw, re.M)
    if not header or int(header[1]) <= 0:
        raise ValueError("missing page size")
    page_size = int(header[1])
    counters = dict(re.findall(r"^([^:\n]+):\s*(\d+)\.$", raw, re.M))
    result = {key: int(counters[label]) * page_size for key, label in GAUGES.items()}
    return {**result, "page_bytes": page_size, "swapouts": int(counters["Swapouts"])}


def read_output(*args):
    return subprocess.check_output(args, text=True, timeout=1, stderr=subprocess.DEVNULL)


def sample():
    started = time.monotonic_ns()
    row = {"utc": datetime.now(timezone.utc).isoformat(), "started_ns": started}
    try:
        row.update(parse_vm_stat(read_output("/usr/bin/vm_stat")))
        row["pressure"] = int(read_output("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"))
        row["cleaned_queue_bytes"] = int(read_output("/usr/sbin/sysctl", "-n", "vm.page_cleaned_count")) * row["page_bytes"]
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
        row["error"] = type(exc).__name__
    return {**row, "monotonic_ns": time.monotonic_ns()}


def compare(rows, *, overhead_upper_bound=None):
    """The live capture has no qualified upper bound. A supplied bound is only for policy tests."""
    if overhead_upper_bound is not None and (type(overhead_upper_bound) is not int or overhead_upper_bound < 0):
        raise ValueError("invalid overhead bound")
    base = GUEST_BYTES + RESERVE_BYTES
    coverage = []
    required = (*GAUGES, "pressure", "swapouts", "cleaned_queue_bytes")
    if not rows or any("error" in r or any(type(r.get(k)) is not int or r[k] < 0 for k in required)
                       for r in rows):
        coverage.append("incomplete counters")
    span = rows[-1]["monotonic_ns"] - rows[0]["monotonic_ns"] if rows else 0
    gaps = [b["monotonic_ns"] - a["monotonic_ns"] for a, b in zip(rows, rows[1:])]
    if (span < WINDOW_NS or any(not 0 < gap <= MAX_GAP_NS for gap in gaps)
            or any(not 0 <= r["monotonic_ns"] - r["started_ns"] <= MAX_GAP_NS for r in rows)):
        coverage.append("incomplete timing coverage")
    vetoes = []
    if any(r["pressure"] != 1 for r in rows if "pressure" in r):
        vetoes.append("abnormal pressure")
    if len({r["swapouts"] for r in rows if "swapouts" in r}) > 1:
        vetoes.append("swapout counter changed")

    def bounds(name):
        values = [r[name] for r in rows if name in r]
        return {"min": min(values), "max": max(values)} if values else None

    raw = bounds("free_bytes")
    existing = list(vetoes)
    candidate = [*vetoes, *coverage]
    if raw is not None and raw["min"] < base:
        existing.append("raw free below guest plus reserve")
    if raw is None or raw["min"] + CACHE_CREDIT_BYTES < base:
        candidate.append("insufficient verified bytes even before host VM overhead")
    if overhead_upper_bound is None:
        candidate.append("host VM overhead bound unavailable")
    elif raw is not None and raw["min"] + CACHE_CREDIT_BYTES < base + overhead_upper_bound:
        candidate.append("insufficient verified bytes including host VM overhead")
    return {
        "scope": "pre-pinning observation only", "samples": len(rows), "window_ns": span,
        "max_sample_gap_ns": max(gaps, default=None), "complete_counter_samples": sum("error" not in r for r in rows),
        "ranges_bytes": {k: bounds(k) for k in (*GAUGES, "cleaned_queue_bytes")},
        "pressure_histogram": dict(Counter(r.get("pressure", "unavailable") for r in rows)),
        "swapouts": bounds("swapouts"), "verified_additional_cache_credit_bytes": CACHE_CREDIT_BYTES,
        "host_vm_overhead_upper_bound_bytes": overhead_upper_bound,
        "existing_window": "DENY" if existing else ("UNAVAILABLE" if coverage else "PASS_WINDOW"),
        "existing_reasons": [*existing, *coverage],
        "candidate_window": "DENY" if candidate else "PASS_WINDOW", "candidate_reasons": candidate,
    }


def capture(directory):
    directory.mkdir(mode=0o700)
    rows = []
    with (directory / "samples.jsonl").open("x", buffering=1) as fp:
        while True:
            row = sample()
            rows.append(row)
            print(json.dumps(row), file=fp)
            if row["monotonic_ns"] - rows[0]["monotonic_ns"] >= WINDOW_NS:
                break
            time.sleep(1)
    with (directory / "comparison.json").open("x") as fp:
        print(json.dumps(compare(rows), indent=2), file=fp)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_evidence_directory", type=Path)
    capture(parser.parse_args().new_evidence_directory)

"""Best-effort, fixed-field serial diagnostics for the disconnected qualification guest."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from guest_cgroup import ROOT, ServiceTree, initialize

COUNTERS = ("memory.current", "memory.peak", "memory.events", "cpu.stat", "pids.current",
            "pids.peak", "pids.events", "cgroup.events")


def snapshot(group):
    record = {"guest_monotonic_ns": time.monotonic_ns()}
    for name in COUNTERS:
        try:
            with (group / name).open("rb") as source:
                data = source.read(2049)
            if len(data) > 2048:
                raise ValueError("counter too long")
            if name.endswith((".stat", ".events")):
                record[name] = {k.decode("ascii"): int(v) for k, v in
                                (line.split() for line in data.splitlines())}
            else:
                record[name] = int(data)
        except OSError as exc:
            record[name] = {"unavailable": f"errno {exc.errno}"}
        except ValueError:
            record[name] = {"unavailable": "invalid kernel counter"}
    return record


def serial(prefix, record):
    # Open an independent description. Never change the supervisor console's flags.
    try:
        fd = os.open("/dev/hvc0", os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY)
        try:
            data = (prefix + json.dumps(record, separators=(",", ":")) + "\n").encode()
            if len(data) <= 2048:
                os.write(fd, data)
        finally:
            os.close(fd)
    except OSError:
        pass  # A stalled/closed diagnostic console must never gate supervision.


def sample():
    for seq in range(600):
        serial("RP_SAMPLE ", {"seq": seq, **snapshot(ROOT / "ollamaservice")})
        time.sleep(.25)


def start_sampler():
    # Separate from the controlled process tree. Slow kernel reads cannot stall its watchdog.
    return subprocess.Popen(["/usr/bin/python3", "-B", "/run/guest_pressure_samples.py", "sample"],
                            stdin=subprocess.DEVNULL, close_fds=True)


def phase(name):
    serial("RP_PHASE ", {"state": name, "guest_monotonic_ns": time.monotonic_ns()})


def controlled_probe(*, lightweight=False):
    initialize()
    if lightweight:
        from guest_resource_checks import check_cgroups
        check_cgroups()
        if len(Path("/proc/swaps").read_text().splitlines()) != 1:
            raise RuntimeError("guest swap must be disabled")
        tree = ServiceTree("ollamaservice", memory=3 << 30, tasks=128, quota=300000)
        limits = {name: (tree.group / name).read_text().strip() for name in
                  ("memory.max", "memory.swap.max", "cpu.max", "pids.max")}
        print("RP_RESULT " + json.dumps({"check": "lightweight_limits", "cpu_count": os.cpu_count(),
                                        "guest_swap_entries": 0, "limits": limits}), flush=True)
    else:
        tree = ServiceTree("ollamaservice", memory=64 << 20, tasks=8, quota=25000)
    sampler = start_sampler()
    try:
        tree.start(["/usr/bin/python3", "-Ic",
                    "import os,time; os.fork(); data=bytearray(12<<20); time.sleep(15)"],
                   env={"PATH": "/usr/bin:/bin"}, timeout=120 if lightweight else 10)
        for _ in range(12):
            tree.check()
            time.sleep(.25)
    finally:
        sampler.kill()
        # close() kills the entire service cgroup before reaping guest children.
        cleanup = tree.close()
        if cleanup["tasks"] or cleanup["populated"]:
            raise RuntimeError("probe group still populated")
        print("RP_RESULT " + json.dumps({"check": "controlled_cleanup", **cleanup}), flush=True)


if __name__ == "__main__" and sys.argv[1:] == ["sample"]:
    sample()

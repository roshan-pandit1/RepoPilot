"""Read-only admission check for the single Stage B load. Does not start anything."""

import argparse
import json
import re
import subprocess
import time

GIB = 1 << 30


def reading():
    pressure = int(subprocess.check_output(
        ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"], timeout=1))
    raw = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=1)
    page_size = int(re.search(r"page size of (\d+) bytes", raw)[1])
    free = int(re.search(r"(?m)^Pages free:\s+(\d+)\.", raw)[1])
    swapouts = int(re.search(r"(?m)^Swapouts:\s+(\d+)\.", raw)[1])
    return {"monotonic_ns": time.monotonic_ns(), "free_bytes": free * page_size,
            "pressure": pressure, "swapouts": swapouts}


def check(*, lightweight=False):
    minimum = (5 if lightweight else 8) * GIB
    first = reading()
    sample = first
    while True:
        print(json.dumps(sample), flush=True)
        if sample["free_bytes"] < minimum or sample["pressure"] != 1 or sample["swapouts"] != first["swapouts"]:
            return False
        if sample["monotonic_ns"] - first["monotonic_ns"] >= 60_000_000_000:
            return True
        time.sleep(1)
        sample = reading()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lightweight", action="store_true", help="4 GiB guest plus 1 GiB host reserve")
    raise SystemExit(0 if check(lightweight=parser.parse_args().lightweight) else 1)

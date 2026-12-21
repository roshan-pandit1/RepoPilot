"""Read-only Stage B sidecar. Run in a fresh evidence directory before the one-shot launcher.

Reads the launcher's launch.json, exit.json and supervisor.log. Never signals a process,
opens an inference endpoint, or gates VM termination. All timestamps are host monotonic ns.
"""

import argparse
import json
from pathlib import Path
import subprocess
import time

from guest_pressure_samples import COUNTERS

ABSENT = "unavailable: no complete pre-stop guest sample"
VZ = "com.apple.Virtualization.VirtualMachine"


def read_command(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=.8, check=True)
    return result.stdout


def processes():
    found = {}
    for line in read_command(["/bin/ps", "-axo", "pid=,rss=,comm="]).splitlines():
        pid, rss, exe = line.strip().split(None, 2)
        name = Path(exe).name
        if name in (VZ, "guest-runtime", "ollama", "llama-server"):
            found[int(pid)] = {"name": name, "rss_kib": int(rss)}
    return found


def safe(read):
    try:
        return read()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return "unavailable: " + type(exc).__name__


def capture(directory):
    # Refuse a late attach or overwrite. Never attribute old/concurrent VMs to the run.
    if (directory / "launch.json").exists() or (directory / "exit.json").exists():
        raise ValueError("start the independent observer before launch")
    deadline = time.monotonic() + 180
    initial = safe(processes)
    with (directory / "host-samples.jsonl").open("x", buffering=1) as stream:
        while time.monotonic() < deadline:
            current = safe(processes)
            pressure = safe(lambda: int(read_command(
                ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"])))
            row = {"host_ns": time.monotonic_ns(), "pressure": pressure,
                   "process_rss_kib": current}
            if isinstance(initial, dict) and isinstance(current, dict):
                row["new_vm_candidate_pids"] = [pid for pid, entry in current.items()
                                                 if pid not in initial and entry["name"] == VZ]
            else:
                row["new_vm_candidate_pids"] = "unavailable: process census missing"
            row["post_exit"] = (directory / "exit.json").is_file()
            stream.write(json.dumps(row) + "\n")
            if row["post_exit"]:
                break
            time.sleep(.25)
    return summarize(directory)


def summarize(directory):
    last, phase, reason = {}, None, None
    cleanup = None
    stop_ns = None
    valid = 0
    observed_tasks = None
    # The supervisor's bounded fixed-format records carry host receipt and guest sample times.
    logfile = directory / "supervisor.log"
    if logfile.exists():
        with logfile.open(errors="replace") as stream:
            for line in stream:
                fields = line.rstrip().split(" ", 2)
                if len(fields) != 3 or not fields[0].startswith("host_ns="):
                    continue
                if fields[1] == "guest_stop":
                    reason = fields[2]
                    if fields[0][8:].isdecimal():
                        stop_ns = int(fields[0][8:])
                elif fields[1] in ("RP_SAMPLE", "RP_PHASE", "RP_RESULT") and len(line) <= 2400:
                    try:
                        stamp = int(fields[0].removeprefix("host_ns="))
                        packet = json.loads(fields[2])
                        if not isinstance(packet, dict):
                            continue
                        if fields[1] == "RP_RESULT":
                            if packet.get("check") in ("daemon_cleanup", "controlled_cleanup"):
                                cleanup = {k: packet[k] for k in ("tasks", "populated")}
                            continue
                        if fields[1] == "RP_PHASE":
                            phase = {"host_ns": stamp, "state": packet["state"]}
                        elif all(key in packet for key in (*COUNTERS, "seq", "guest_monotonic_ns")):
                            last = {**packet, "host_ns": stamp}
                            valid += 1
                            if isinstance(packet["pids.current"], int):
                                observed_tasks = max(observed_tasks or 0, packet["pids.current"])
                    except (ValueError, KeyError, TypeError):
                        continue
    filename = directory / "exit.json"
    exit_record = {}
    # A separate launcher may still be completing exit.json. Only this observer waits.
    for _ in range(4):
        try:
            exit_record = json.loads(filename.read_text())
            break
        except FileNotFoundError:
            break
        except (OSError, ValueError):
            time.sleep(.05)
    code = exit_record.get("returncode")
    reasons = {0: "supervisor completed", 74: "host pressure cutoff", 75: "host pressure read failure", 76: "outer deadline",
               77: "controlled pressure cutoff"}
    return {"valid_guest_samples": valid, "last_sample": last or ABSENT,
            "last_guest_counters": {key: last.get(key, ABSENT) for key in COUNTERS},
            "max_sampled_tasks": observed_tasks if observed_tasks is not None else ABSENT,
            "last_model_phase": phase or "unavailable: no model phase received",
            "supervisor_exit": code if code is not None else "unavailable: no exit record",
            "termination": reason or reasons.get(code, exit_record.get("host_observer_stop")
                                                  or "unavailable: no termination reason recorded"),
            "last_sample_age_at_stop_ns": (stop_ns - last["host_ns"] if stop_ns and last else
                                           "unavailable: missing stop or sample timestamp"),
            "guest_cleanup": cleanup or "unavailable: no final guest cgroup cleanup record",
            "post_processes": exit_record.get("post_processes", "unavailable: no post-stop census"),
            "guest_exit_code": "unavailable: VZ does not report a Linux process exit status"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    summary = capture(args.directory)
    with (args.directory / "telemetry.json").open("x") as dest:
        json.dump(summary, dest, indent=2)
        dest.write("\n")

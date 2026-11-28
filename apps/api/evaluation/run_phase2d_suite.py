"""Opt-in backend regression on new, marked, internal-only PostgreSQL targets.

The caller supplies the already built test image and the retained *synthetic*
trusted-demo evidence. This runner never targets an existing project database,
never deletes volumes, and propagates pytest's exit status.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[3]


def command(args, *, cwd=None, env=None, stdout=None, stdin=None, check=True):
    result = subprocess.run(args, cwd=cwd, env=env, stdin=stdin,
                            stdout=stdout if stdout is not None else subprocess.PIPE,
                            stderr=subprocess.PIPE)
    if check and result.returncode:
        # Do not print arguments or raw diagnostics that could contain credentials.
        raise RuntimeError(f"{Path(args[0]).name} failed with exit {result.returncode}")
    return result


def docker(args, **kwargs):
    return command(["docker", *args], **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="test image built from apps/api/Dockerfile.test")
    parser.add_argument("--trusted-demo", type=Path, required=True,
                        help="retained developer-authored synthetic demo evidence")
    parser.add_argument("--artifact-parent", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=1200)
    args = parser.parse_args()
    if not 60 <= args.timeout <= 3600:
        raise SystemExit("timeout must be between 60 and 3600 seconds")
    parent = args.artifact_parent.resolve(strict=True)
    fixture = args.trusted_demo.resolve(strict=True)
    if not parent.is_dir() or not fixture.is_file() or parent.is_relative_to(REPO):
        raise SystemExit("artifact parent and synthetic evidence must exist outside the source checkout")
    if shutil.disk_usage(parent).free < 5 * 1024**3:
        raise SystemExit("at least 5 GiB of free host storage is required")
    if docker(["context", "show"]).stdout.decode().strip() != "desktop-linux":
        raise SystemExit("refusing a Docker context other than local desktop-linux")
    if docker(["info", "--format", "{{.Name}}"]).stdout.decode().strip() != "docker-desktop":
        raise SystemExit("unexpected Docker daemon")
    if command(["git", "status", "--porcelain=v1"], cwd=REPO).stdout:
        raise SystemExit("commit or otherwise preserve source changes before this reproducible run")
    commit = command(["git", "rev-parse", "HEAD"], cwd=REPO).stdout.decode().strip()
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise SystemExit("invalid source commit")
    docker(["image", "inspect", args.image])

    root = Path(tempfile.mkdtemp(prefix="repopilot-phase2d-suite-", dir=parent))
    root.chmod(0o700)
    print("private evidence directory:", root, flush=True)
    copy = root / "checkout"
    git_env = {"PATH": os.defpath, "HOME": str(root), "GIT_TERMINAL_PROMPT": "0"}
    command(["git", "clone", "--no-local", "--no-hardlinks", str(REPO), str(copy)], env=git_env)
    if command(["git", "rev-parse", "HEAD"], cwd=copy, env=git_env).stdout.decode().strip() != commit:
        raise RuntimeError("isolated source commit mismatch")
    command(["git", "cat-file", "-e", "30705da4c044192cab4ac207e253ab8e8a1bd100^{commit}"],
            cwd=copy, env=git_env)
    evidence = root / "trusted-demo-synthetic.json"
    with fixture.open("rb") as source, evidence.open("xb") as target:
        shutil.copyfileobj(source, target)
    evidence.chmod(0o644)  # The containing directory is owner-only.
    results = root / "results"
    results.mkdir(mode=0o777)
    results.chmod(0o777)  # Only the isolated unprivileged test user writes here.

    suffix = secrets.token_hex(8)
    tag = "repopilot-p2d-suite-" + suffix
    net, volume, pg, test = (tag + item for item in ("-net", "-pg", "-postgres", "-pytest"))
    main_db = "repopilot_5b2b_" + suffix
    capture_db = "repopilot_capture_disposable_" + suffix
    drift_db = "repopilot_5b1_checks_" + suffix
    label = "repopilot.phase=2d-suite"
    for kind, name in (("network", net), ("volume", volume), ("container", pg), ("container", test)):
        if docker([kind, "inspect", name], check=False).returncode == 0:
            raise RuntimeError("disposable resource name collision")
    started_pg = False
    exit_code = 1
    try:
        docker(["network", "create", "--internal", "--label", label, net])
        docker(["volume", "create", "--label", label, volume])
        if docker(["network", "inspect", "-f", "{{.Internal}}", net]).stdout.decode().strip() != "true":
            raise RuntimeError("test network is not internal")
        docker(["run", "-d", "--name", pg, "--label", label, "--network", net,
                "--mount", f"type=volume,src={volume},dst=/var/lib/postgresql/data",
                "-e", "POSTGRES_USER=repopilot_fixture", "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e", "POSTGRES_DB=" + main_db, "pgvector/pgvector:pg16", "postgres", "-p", "15432",
                "-c", "max_wal_size=1GB", "-c", "shared_buffers=128MB", "-c", "max_connections=40"])
        started_pg = True
        for _ in range(90):
            if docker(["exec", pg, "pg_isready", "-p", "15432", "-U", "repopilot_fixture",
                       "-d", main_db], check=False).returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("disposable database did not become ready")

        def sql(database, statement):
            return docker(["exec", pg, "psql", "-p", "15432", "-U", "repopilot_fixture", "-d", database,
                           "-v", "ON_ERROR_STOP=1", "-Atc", statement]).stdout.decode().strip()

        if sql(main_db, "SELECT current_database(),current_user,count(*) FROM information_schema.tables WHERE table_schema='public'") != main_db + "|repopilot_fixture|0":
            raise RuntimeError("disposable database identity or empty schema mismatch")
        sql(main_db, "CREATE ROLE capture_fixture LOGIN SUPERUSER")
        for db, owner, marker in ((main_db, "repopilot_fixture", "repopilot-phase2d-suite-v1"),
                                  (capture_db, "capture_fixture", "repopilot-synthetic-capture-v1"),
                                  (drift_db, "capture_fixture", "repopilot-synthetic-capture-v1")):
            if db != main_db:
                sql(main_db, "CREATE DATABASE " + db + " OWNER " + owner)
            sql(main_db, "COMMENT ON DATABASE " + db + " IS '" + marker + "'")
            sql(db, "CREATE EXTENSION vector")
        base = "postgresql+psycopg://"
        variables = {
            "APP_ENV": "test", "INVESTIGATION_REAL_ENABLED": "false", "PATCH_LOCAL_MODEL_ENABLED": "false",
            "RP_PHASE2D_MAIN_URL": base + "repopilot_fixture@127.0.0.1:15432/" + main_db,
            "RP_PHASE2D_CAPTURE_URL": base + "capture_fixture@127.0.0.1:15432/" + capture_db,
            "RP_PHASE2D_DRIFT_URL": base + "capture_fixture@127.0.0.1:15432/" + drift_db,
            "RP_TRUSTED_DEMO_EVIDENCE": "/fixtures/trusted-demo.json",
        }
        env_args = [item for key, value in variables.items() for item in ("-e", key + "=" + value)]
        shell = (
            "mkdir -p /tmp/test-checkout && "
            "tar -C /source -cf /tmp/test-source.tar . && "
            "tar -C /tmp/test-checkout -xf /tmp/test-source.tar && "
            "chown -R app:app /tmp/test-checkout && "
            "exec su -s /bin/sh app -c 'cd /tmp/test-checkout/apps/api && git --version && "
            "python -m pytest -p evaluation.phase2d_targets --collect-only -q >/tmp/collection.txt && "
            "tail -n 3 /tmp/collection.txt && "
            "python -m pytest -p evaluation.phase2d_targets -q -p no:cacheprovider "
            "--durations=20 --junitxml=/results/backend-junit.xml'"
        )
        args_docker = ["docker", "run", "--name", test, "--user", "0", "--label", label,
                       "--network", "container:" + pg,
                       "--mount", f"type=bind,src={copy},dst=/source,readonly",
                       "--mount", f"type=bind,src={results},dst=/results",
                       "--mount", f"type=bind,src={evidence},dst=/fixtures/trusted-demo.json,readonly",
                       "--tmpfs", "/tmp:rw,size=768m", *env_args, args.image, "sh", "-c", shell]
        with (root / "pytest.log").open("xb") as log:
            process = subprocess.Popen(args_docker, stdout=log, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + args.timeout
            while process.poll() is None:
                time.sleep(3)
                if time.monotonic() > deadline or shutil.disk_usage(parent).free < 3 * 1024**3:
                    docker(["stop", "-t", "10", test], check=False)
                    break
            exit_code = process.wait(timeout=30)
        with (root / "postgres.log").open("xb") as log:
            docker(["logs", pg], stdout=log, check=False)
        print("pytest exit:", exit_code, "source commit:", commit, flush=True)
    finally:
        for name in (test, pg):
            if name == pg and not started_pg:
                continue
            identity = docker(["inspect", "-f", '{{index .Config.Labels "repopilot.phase"}}', name], check=False)
            if identity.returncode == 0 and identity.stdout.decode().strip() == "2d-suite":
                docker(["stop", "-t", "10", name], check=False)
        print("owned containers stopped; test volume and evidence retained", flush=True)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

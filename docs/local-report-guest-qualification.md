# Local report execution in the ARM64 guest

## Execution boundary

The qualification worker boots a fresh Debian guest with Apple Virtualization.framework. The supervisor checks the kernel, root disk and runtime media from open, unlinked APFS clones and attaches the verified files read-only. The VM has no NIC or host directory share. A private pipe connects one worker to one supervisor. Virtio connects that supervisor to its VM. The guest starts Ollama with cloud access disabled inside a separate network namespace. Only its loopback interface is up. Guest firewall tests cover an unprivileged process outside the namespace and the daemon UID inside it. The trusted computing base includes the host operator, macOS, the guest kernel and the ledger owner.

The worker checks both the executable's code-directory hash and the running supervisor's code signature. The signed reasoning profile requires a fresh 32-byte challenge. The worker signs the challenge, canonical approval digest and exact chat-body digest with its operator-enrolled Ed25519 key. The signed supervisor verifies the signature and the body digest before forwarding the last frame. The guest accepts one connection, in order, for status, tags, model metadata and one chat. The reasoning route sends the approved bytes to the fixed guest-loopback Ollama HTTP endpoint. The controlled build sends those bytes to its HTTP fixture. Signer keys, executable images and model files stay outside Git.

The authenticated report API exposes `prepare_reasoning` and `release_reasoning` in the isolated test configuration. The separate operator approves the held job in the durable ledger. A v3 approval binds the job, owner, tenant, session, model, synthetic case, evidence, request hash, supervisor code-directory hash and expected response kind. Preparing and releasing both require the normal application authorization. The worker rechecks current access, lease and evidence before claiming. The ledger records the start of a single guest handoff before the worker signs it. A failed or ambiguous delivery spends that attempt. A second claim for the same case and response kind in the same experiment ledger is rejected across jobs. The experiment must retain one ledger throughout. Controlled v1/v2 approvals remain ineligible for genuine execution.

The signed rehearsal uses the normal application, dispatcher, Redis, Celery, PostgreSQL and Virtio transport. The enrolled rehearsal executable contains its test worker's public key and returns controlled responses. The operator's application settings pin the matching code-directory hash and require the controlled response kind. An operator who can replace the application or roll back its private ledger is outside this trust boundary.

## Kernel enforcement

| Probe | Observation |
|---|---|
| Parent and detached child allocating 20 MiB each | Both appeared in the service cgroup. Aggregate memory reached 45,465,600 bytes. |
| CPU quota of 25,000 µs per 100,000 µs | The kernel recorded throttling in 21 periods. |
| 48 MiB aggregate memory cap | Peak reached 50,331,648 bytes. The kernel recorded a group OOM kill. |
| Four-task cap | The kernel recorded a PID-limit event with four tasks present. |
| Two-second workload deadline | The supervisor detected the deadline, killed the cgroup and reaped orphaned descendants. All three probes ended with zero tasks and an unpopulated cgroup. |

The service uses `memory.max`, zero swap, group OOM, `cpu.max`, `pids.max` and `cgroup.kill`. The daemon and its descendants inherit the same cgroup across fork and exec. The unprivileged pre-launch verifier reads and hashes the model blobs inside the service cgroup, advises the kernel to evict the clean streaming window, then execs Ollama. A cgroup peak includes memory charged to that cgroup. macOS VM overhead and the rest of the guest have separate accounting.

## Controlled application results

| Observation | Signed controlled report | Invalid controlled response |
|---|---:|---:|
| Report jobs | 1 | 1 |
| Outbox publish attempts | 4 | 4 |
| Ledger claims | 1 | 1 |
| Worker executions that claimed the report | 1 | 1 |
| Persisted reports | 1 | 0 |
| Result after WebKit refresh | Controlled report reopened | Explicit validation failure reopened |

The signed run created the investigation through WebKit, prepared and released the report through the authenticated backend API, and reopened its persisted result in WebKit at 390 × 812. Release before approval returned 409. The malformed response used the existing controlled browser actions and produced `model_output_invalid`. The disposable fixture used a synthetic commit identifier. These runs establish behavior of the application and transport, with no independent assessment of diagnostic quality.

A third disposable run used an incorrect worker signing key with the enrolled rehearsal supervisor. The supervisor rejected the frame. The ledger recorded one claim and one handoff start. The dispatcher delivered the job again, and the spent approval prevented another handoff. The job ended with `model_not_enabled` after two job attempts and zero persisted reports.

Linux Ollama 0.40.16 reported the pinned Qwen registry digest `dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364`. Its GGUF weights are 4,683,074,048 bytes with SHA-256 `60e05f2100071479f596b964f89f510f057ce397ea22f2833a0cfe029bfc2463`. The positive run verified the CPU loader, reported zero loaded models, recorded a 36,671,488-byte daemon-cgroup peak and ended with zero daemon and relay tasks. Verification plus daemon startup to metadata readiness took 5.95 seconds. The worker's report task took 14.53 seconds including guest startup, controlled response, validation and cleanup. Actual model residency, token usage, load latency, generation latency and diagnostic quality remain unmeasured.

## Reproducing the non-inference checks

Use the retained approved ARM64 kernel and Debian disk and the exact read-only runtime media with SHA-256 `cfa09d13ffe249b2bbb3185d75fc51807b781cf28597e66a5a1a4904001d507e`. The builder checks this media digest. Use a fresh owner-only output directory for each build. The following commands build the resource probe and the no-generation rehearsal respectively.

```sh
python apps/api/evaluation/build_guest_runtime.py "$probe_dir" --metadata-media "$runtime_media"
python apps/api/evaluation/build_guest_runtime.py "$rehearsal_dir" --metadata-media "$runtime_media" --load-stage rehearsal
"$probe_dir/guest-runtime" "$kernel" "$guest_disk" "$runtime_media"
"$rehearsal_dir/guest-runtime" "$kernel" "$guest_disk" "$runtime_media"
```

For a signed controlled report, build with `--daemon-relay --worker-public-key "$rehearsal_public_key" --rehearse-worker`. The worker's private 32-byte key belongs in the owner-only enrollment directory, mode 0600, separate from guest media. Verify the executable and enroll its exact code-directory hash in the isolated test application's reasoning guest settings with rehearsal enabled. Use the existing marked synthetic full-stack environment and an owner-only experiment ledger. The archived acceptance driver contains the executed calls and assertions. Build outputs, run evidence and ledger state must be kept separate.

The load-only executable is a separate profile without a host request channel. The proposed operation is one empty-message load, a resident digest check, one empty-message unload and a final empty model list. The service lifetime is bounded to 120 seconds including its pre-launch verification. A 150-second outer limit also covers guest boot and cleanup. Both load-shaped requests in the rehearsal go to its in-guest controlled responder. Actual load and reasoning require separate operator decisions.

## Load-stage gate

Earlier rehearsals stopped when the host reported memory-pressure level 2. This happened with 8 GiB and 7 GiB VM allocations. After switching to uncached host image reads, moving blob verification into the service group and evicting its streaming verification window, the 7 GiB rehearsal completed on the 16 GiB, 12-logical-CPU Mac. The load-only profile assigns four vCPUs, with 6 GiB, three CPU equivalents, 128 tasks and zero swap for Ollama. Host pressure is checked at startup and every 250 ms during this stage. The rehearsal reported zero loaded models from the real daemon, zero OOM or PID-limit events and zero remaining service tasks. Only a separately approved genuine load can establish whether those limits accommodate the model.

The separately compiled load-only supervisor passed strict code-signature verification. Its SHA-256 is `a9474f5f81d00114bde449c5869df6c7758f16bd888eafbd8f72533911b0ca38` and its code-directory hash is `cb35553a5cc7570617b2055783f818cd694d870f`. Its execution requires separate approval for one load/unload attempt with empty messages, zero retries, an 8,192-token context and a 30-second keep-alive. It has no report relay. A deadline, non-normal host pressure, cgroup violation, unexpected identity, output or resident state fails qualification and triggers cleanup. The subsequent three synthetic report calls require their own approval after the load evidence is reviewed.

## Release regression

The final full backend run on a fresh disposable PostgreSQL cluster collected 1,989 tests. It finished in 275.29 seconds with 1,933 passed, 56 skipped, zero failures and zero errors. Twenty cases from `test_guest_report_runtime.py` are included in that total. The skips required opt-in worker or macOS sandbox environments (26), additional explicitly marked PostgreSQL targets (20), isolated synthetic execution or benchmark capture (6), a disposable parser broker (2), approved real-source capture (1), or a trusted host report (1). Pytest emitted one configuration warning and Alembic emitted one deprecation warning. Ruff and the Git whitespace checks passed. A preceding interrupted invocation stopped at 90% and produced no JUnit result.

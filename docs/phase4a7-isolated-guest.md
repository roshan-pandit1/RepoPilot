# Phase 4A.7: isolated guest qualification

**Status: PARTIAL. No model was loaded and no inference was performed.**
The application report provider, production defaults and operator-v2 real
transport guard remain unchanged. A virtio listener registration is not
proof of a guest or an authenticated report transport.

## Artifacts and host

- Official Debian 12 `nocloud` ARM64 RAW, build `20261130-2678`:
  3,221,225,472 bytes; SHA-512
  `e09f2d9ff467b4e7ab21cf8b12efbc8a4a63686a2643e9d9ef0cab53c8c2b30947e7de6127606222853841762c25dfba094ec09f678d65c6064fe5dc483495ae`.
  It matched Debian's HTTPS-published checksum. Debian states that current
  cloud-image checksum lists are unsigned; no publisher signature was verified.
- Official Ollama Linux ARM64 v0.40.16 archive: 1,600,610,073 bytes; SHA-256
  `e45b8e6dcb86cb9f3057396351655079c9a4879b4ced2678c9350d375dcbc224`,
  matching the official release asset digest. No detached archive signature
  was verified. Its `bin/ollama` is an ARM64 Linux ELF, but has not been run.
  The project is MIT licensed and the archive contains third-party notices;
  bundled GPU components and their licensing were not independently qualified.
- The acquired files are in owner-only local directories, outside Git. The
  retained Qwen model artifacts were not modified or attached to a guest.
  The checked host has 16 GiB RAM, 12 logical CPUs and hardware virtualization.

The no-boot Apple Virtualization.framework preflight validated a configuration
with four CPUs, 10 GiB, zero network devices and one virtio socket, and a
separate test validated owned writable and read-only RAW attachments. These
are configuration checks, not guest boot, inference or resource isolation.

## No-model guest attempts

Each boot used a new owner-only writable copy of the verified RAW, with two
CPUs, 4 GiB RAM, no network device, no model attachment and a 120-second
watchdog. Apple Virtualization's start callback succeeded. The EFI attempt
produced no serial output; a separate graphics capture was black and
inconclusive. A direct-kernel attempt used kernel and initrd extracted from
the verified RAW, independently rehashed, with `console=hvc0`. It also timed
out without serial output. Neither outcome proves a guest boot.

The Debian kernel has virtio-console built as a module, absent from its stock
initrd. A project-derived initrd adding that verified module and a fixed
startup hook was tried separately; it also timed out. A final no-model
diagnostic attached an exclusive 8 MiB scratch disk. Its initrd hook would
write a marker only after checking the guest block-device identifier and exact
size. The VM stopped at the watchdog, serial stayed empty, and the scratch
remained all zero. This is ambiguous: the initramfs may not have run, or the
device, identifier or hook may not have matched. No virtio exchange was
observed. Owned supervisor processes were stopped.

The derived initrd is project-created, not publisher-signed. Its construction
is retained in local qualification artifacts rather than a reproducible
committed tool. The Swift supervisor is experimental; successful framework
start and its synthetic listener are not a supported guest provisioning or
transport qualification. The diagnostic result file is a labeled summary;
raw stdout for the direct attempts was not retained as a standalone log.

## Security and application boundary

The experimental Unix peer helper checks kernel-reported UID and PID on an
already-connected socket and enforces one claim per wrapper. Its tests include
wrong peers, disconnections, timeout behavior, concurrent claims and a separate
process. Another test demonstrates that delegated descriptors can retain an
exited creator's credentials. UID/PID do not establish executable identity,
supervisor liveness, VM identity, exclusive access or durable authorization.
The helper is not connected to the report worker and does not alter the
operator-v2 transport guard. A genuine guest-to-worker handoff remains blocked
until a supervised, authenticated guest relay is actually qualified.

The final full backend regression against a fresh disposable PostgreSQL
cluster passed **1,907 tests**, with 56 skips and two warnings. The skipped
tests require separately configured service, platform or model prerequisites.
The peer-credential selection passed 15 tests, included in the full count.
Ruff and `git diff --check` passed. No frontend source was changed.

The proposed model-load stage still requires a separate approval after the
non-inference gates pass. The retained three-call reasoning experiment and
its limits are unchanged. MVP release remains NO_GO.

# Phase 4A.8: Linux guest boot and fixed-message transport

**Verdict: PARTIAL.** A minimal Linux guest boot and two-way virtio-socket
fixture were observed. The report-worker handoff and model-capable runtime
boundary remain unqualified. No model was attached, loaded or run.

## Debian diagnostic and reference comparison

The Phase 4A.7 direct-boot result reported a successful Virtualization
framework start callback and no serial output. That callback was not proof
of guest startup. A fresh independent reference probe used Apple's documented
direct Linux boot loader and stdio console, two virtual CPUs, 2 GiB guest RAM,
no network device and a new copy of the retained Debian image. Configuration
validation and the start callback succeeded, but the 75-second watchdog
expired with zero serial bytes. The VM was forcibly stopped successfully.

A second attempt added an 8 MiB scratch disk with an exact fixed sentinel. A
derived initramfs hook was intended to write a marker only to a block device
of the expected size and sentinel. The callback again succeeded, the serial
log remained empty and the sentinel remained without the hook marker after
the watchdog stopped the VM. A repeated run from the saved reference source
had the same observations. The marker result is inconclusive: an unobserved
hook, absent device, delayed initialization or another boot problem can all
produce it. The original and copied Debian disk digests matched afterward.

The retained Debian kernel configuration contains `CONFIG_VIRTIO_CONSOLE=m`
and `CONFIG_VIRTIO_PCI=m`; the stock initramfs contains the virtio PCI and
block modules but not the console module. The disk's GPT root partition ID
matches the command line. A project-created diagnostic initramfs added the
console module and a separate post-udev marker hook; it was not publisher
signed. Inspection of the archive confirms the original `udev` script is
present, and the overlay replaces the init-top `ORDER` file. An earlier
comment during this run incorrectly suggested that the udev script itself
had been replaced. No cause of the silent Debian-kernel attempt was established.

Apple's [command-line example](https://developer.apple.com/documentation/virtualization/running-linux-in-a-virtual-machine)
uses `VZLinuxBootLoader` and a virtio console attached to stdio. Its Fedora
`rd.break` example is not treated as a Debian initramfs contract. The previous
black graphics capture remains inconclusive; this phase did not need a new GUI
capture after serial output became available with the local reference kernel.

## Working offline reference

The installed Docker Desktop 4.95.0 application passed `codesign --verify
--strict` outside the sandbox, and its signing chain identified Docker Inc.
Its sealed `Resources/linuxkit/kernel` SHA-256 matched both its signed
CodeResources entry and the copied diagnostic kernel:

`7ec1873712c3254106416610efe0caeff959956b51e9cdb70fc9d0abbda4b266`

Its embedded configuration reports `CONFIG_VIRTIO_CONSOLE=y`,
`CONFIG_VIRTIO_PCI=y`, `CONFIG_VIRTIO_BLK=y`, `CONFIG_VIRTIO_VSOCKETS=y`
and `CONFIG_EXT4_FS=y`. It reports `CONFIG_BLK_DEV_INITRD` disabled, so this
diagnostic boots the retained Debian disk directly rather than supplying an
external initramfs. The existing Debian RAW SHA-512 was verified as:

`e09f2d9ff467b4e7ab21cf8b12efbc8a4a63686a2643e9d9ef0cab53c8c2b30947e7de6127606222853841762c25dfba094ec09f678d65c6064fe5dc483495ae`

The working reference uses `VZLinuxBootLoader`, a fresh read-only disk copy,
two CPUs, 2 GiB guest RAM, a serial console, one virtio socket and no network
device or shared host directory. The guest runs a fixed `/bin/sh` as PID 1;
the console showed Linux `7.0.14-linuxkit`, a read-only ext4 root, and Debian
12 from the guest's `/etc/os-release`. It then powered off, with the framework
reporting `guestDidStop`. The guest reported that it could not write wtmp on
the read-only filesystem. Three subsequent fixture runs also reached guest
shutdown. This is a minimal shell, not a verified normal Debian systemd boot
or proof that the mismatched Debian 6.1 kernel modules support this kernel.

The final fixed-message run recorded **11 passed, 0 failed** checks: kernel,
read-only root, Debian identity, failed connection to an unbound guest-to-host
port, valid and invalid guest-to-host messages, a host-to-guest request, both
host-side responses, observed host-side connection closure and guest shutdown.
The unbound connection produced `ConnectionResetError`. The valid guest
request received `CONTROLLED`, the invalid one received `REJECT`, and the
guest observed EOF on both. The host received the guest reply and observed
EOF. The fixture's messages and rejection are not an authentication protocol.

An earlier fixture run verified both guest-to-host replies but did not issue
the shutdown command because the driver failed to recognize a shell prompt
prefix; the watchdog forcibly stopped it. The driver was corrected and the
exchange and clean shutdown repeated. The first saved-source run recorded
**9/10** because its parser expected an early kernel log line that was not
captured. The driver was corrected to collect `uname` before sending the
longer exchange script. Later saved-source runs passed 10/10 and then 11/11
after adding the unbound-port check. Those failed checks remain part of the
record; the final 11 checks are one run, not an independent benchmark.

The host used macOS 27.2.1 on arm64, with 16 GiB physical memory and 12
logical CPUs reported by `sysctl`. The 2 GiB value is the configured guest
memory, not a measured hard limit on all host processes. The probe has a
75-second VM watchdog, a 10-second stop callback timeout and an outer
120-second driver deadline. The driver polls serial output and terminates
the process after it exceeds 2 MiB; output can exceed that threshold between
polls. No memory-pressure or malicious-host isolation guarantee was measured.

## Reproduction

The [reference source](../apps/api/evaluation/phase4a8_linuxkit_vsock.swift)
pins the retained kernel and Debian image hashes, requires a new private
workspace, creates copies, and attaches the guest disk read-only. The
[driver](../apps/api/evaluation/phase4a8_vsock_driver.py) creates a new
evidence directory and sends only fixed local diagnostic commands. The
[entitlements file](../apps/api/evaluation/phase4a8_virtualization.entitlements)
is for an ad-hoc signed local binary. Recheck the installed Docker application's
signature and its sealed kernel hash before running; the source deliberately
rejects different artifacts. The copied LinuxKit kernel is an experimental
reference input, not a supported RepoPilot production image.

From the repository root, with `PROBE_ROOT` an existing new owner-only
directory, `KERNEL` the verified local kernel and `IMAGE` the verified Debian
RAW, the sequence is:

```sh
swiftc apps/api/evaluation/phase4a8_linuxkit_vsock.swift -o "$PROBE_ROOT/probe"
codesign --force --sign - --entitlements apps/api/evaluation/phase4a8_virtualization.entitlements "$PROBE_ROOT/probe"
codesign --verify --strict "$PROBE_ROOT/probe"
python3 apps/api/evaluation/phase4a8_vsock_driver.py "$PROBE_ROOT/probe" "$KERNEL" "$IMAGE" "$PROBE_ROOT/evidence"
```

`evidence` must not exist beforehand. The driver writes `summary.txt`,
`events.log`, `serial.log` and a new guest copy under that directory. A
sandboxed run may reject virtualization as unavailable even when the host
supports it; the successful run used the approved execution environment
outside that sandbox. No system security setting was changed.

## Runtime decision and remaining gates

Apple Virtualization.framework is the lowest-change reference proven here:
the fixed fixture booted and exchanged messages without downloading a new
kernel or starting the installed Docker stack. The installed UTM 5.0.8
application also passed signature verification outside the sandbox, but
was not started or compared by running a guest. A sandboxed signature check
had misleadingly reported both applications invalid; the unrestricted
verification corrected that observation. UTM and a native unauthenticated
Ollama listener do not yet satisfy the report-worker requirements on the
evidence in hand.

The guest has no configured network device or host filesystem share in this
fixture. Its virtio socket intentionally reaches the host fixture, so this
is not a proof of complete egress confinement or exclusive client access.
The signed-kernel reference has not been qualified as a supported service
environment. Supervisor executable and guest identity, exclusive report
access, process-tree resource supervision, lifecycle control and the
job-bound operator-v2 worker transport still need adversarial verification.
The existing [peer helper](../apps/api/app/modules/patches/guest_peer.py)
explicitly states that PID and UID do not prove those properties. The report
adapter still requires its existing guarded transport; this fixture was not
connected to it. No model-loading approval request is ready.

## Focused checks

- `pytest -q tests/test_phase4a8_vsock_driver.py tests/test_guest_peer.py`:
  **21 passed, 0 failed, 0 skipped**. This includes six driver parser and
  preservation cases and 15 existing peer-helper cases; the selections are
  not additional to that total.
- Swift reference compilation and ad-hoc signature verification passed.
  Six explicit Swift argument, path, workspace and artifact guard checks
  passed for the saved working reference.
- Ruff passed for the new Python driver and its tests. The full backend suite
  was not run in this phase: application and shared backend code were not
  changed.

The retained evidence is in a private local diagnostics directory outside
Git. `artifact-provenance.json` records the local signature checks and
artifact hashes. `final-evidence-v5/summary.txt`, `events.log` and
`serial.log` contain the final run; earlier failed and corrected attempts
remain alongside them. No historical database, model artifact or protected
project was attached.

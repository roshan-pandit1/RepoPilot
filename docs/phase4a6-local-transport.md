# Phase 4A.6: local report transport

**Status: PARTIAL. Genuine inference remains disabled.** No reasoning model
was loaded or executed. The production provider and retrieval defaults, the
job-bound approval contract and the operator-v2 transport guard are unchanged.

## Runtime decision

The native Ollama 0.40.16 listener has no demonstrated exclusive-client
boundary. Ollama documents that its local API does not require authentication:
<https://docs.ollama.com/api/authentication>. A sandbox that confines the
daemon itself does not prevent another local process from connecting to its
loopback listener. An authenticated proxy alone would leave the direct
listener reachable. The existing guard must therefore remain closed.

The candidate for further qualification is a dedicated ARM64 Linux VM using
Apple Virtualization.framework, no network interface, a narrowly scoped
host/guest virtio socket relay, guest-local Ollama and read-only verified
model data. Apple documents the relevant [Linux VM configuration](https://developer.apple.com/documentation/virtualization/creating-and-running-a-linux-virtual-machine)
and [virtio socket device](https://developer.apple.com/documentation/virtualization/vzvirtiosocketdeviceconfiguration).
This is a proposed architecture, not a proven isolation boundary. It still
needs an authenticated/exclusive relay, supervised VM lifetime and resource
controls, guest and daemon identity, egress checks and adversarial tests.

The observed Apple-silicon host has 16 GiB memory, 12 CPUs and approximately
34 GiB free storage. The Virtualization framework is installed and can be
imported by Swift; this does not establish VM entitlement or guest startup.
In the inspected RepoPilot toolchain and qualification directories no guest
image, kernel or initrd was located; no compatible verified Linux Ollama
runtime was located there. A preliminary 4-vCPU, 8–10 GiB VM estimate is
unmeasured and must not be treated as an available reservation. Guest OS and
runtime acquisition and VM provisioning require separate user authorization.
No VM or guest was created in this phase.

## Controlled socket evidence

Tests start a fixed synthetic HTTP responder on an owner-only temporary Unix
socket. The existing Ollama report adapter sends its synthetic request over
`httpx.AsyncHTTPTransport(uds=...)`, verifies metadata, consumes a one-use
test ledger approval and handles controlled success and failure responses.
The operator-v2 guard rejects direct socket transport. A separate worker test
bridges its existing `MockTransport` to the fixture socket using a test-only
monkeypatch. That verifies controlled persistence through the worker but is
not a direct, authorized real-provider worker transport and does not prove a
real Ollama handoff. A provider-injection regression verifies the controlled
worker rejects a caller-supplied provider. No external traffic is intended.

An initial full backend run used the established deny-outbound sandbox without
a Unix-socket exception: five socket tests failed, 1,887 passed and 56 were
skipped. The separate socket selection passed seven tests with a sandbox rule
allowing only the exact owned fixture socket path. A separate canary observed
that another Unix socket was still denied. The failed full run is retained as
evidence; a fresh full run uses the same path-specific exception.
That fresh full backend run passed **1,892 tests**, with 56 skips and two
warnings, against a new marked disposable PostgreSQL cluster. Its sandbox
permitted only the cluster port and the exact owned fixture socket for
outbound connections. The socket tests' seven passes are included in the
full-suite count and must not be added again. The skipped integrations
require separately configured environments or execution authorization.
Ruff and `git diff --check` passed. Frontend source was unchanged and no
frontend tests were rerun in this phase.

## Remaining requirements

The authenticated application/worker must be connected to a verified,
exclusive service capability without weakening the existing guard. Exact
model, runtime, request bytes, job, session, one-use approval and current
evidence and access must remain bound through claim and publication. The
selected runtime must demonstrate client exclusivity, egress control and
process/resource supervision; no metadata-only result proves actual model
loading or a hard memory bound. Actual model memory, latency, token usage and
diagnostic quality remain unmeasured.

The frozen proposal remains at most three synthetic calls, no automatic
retries, estimated 4,096-token input budget, 1,024 output tokens, 8,192
context and 30 seconds per call. These are not authorization to run inference.
An exact model-loading and inference request should be presented only after
the runtime and application gates pass. MVP release remains NO_GO.

## Draft staged execution proposal — not authorized or ready

After a guest, relay, process supervision, model identity and access controls
have independently passed their non-model checks, a separate approval could
authorize **one model-load attempt** of the retained `qwen2.5-coder:7b`
artifact, with no issue text, source, benchmark query or generation prompt.
The proposed operation is `POST /api/chat` with `messages: []` and a bounded
30-second keep-alive, followed by an empty-message unload with `keep_alive: 0`
and a check that the model is no longer listed as running. The
[Ollama v0.40.16 API documentation](https://github.com/ollama/ollama/blob/v0.40.16/docs/api.md)
describes empty-message loading and unloading. No such request was sent here.

The preliminary budget is a 4-vCPU VM with 10 GiB guest memory and one
attempt, with a separately proposed **120-second load watchdog**. That 120
seconds is a new load-only limit requiring explicit approval; it does not alter
the 30-second limit on each of the three later report calls. The VM memory
setting bounds guest RAM only if the eventual VM configuration establishes it;
host process overhead and total host memory pressure need independent
supervision. Abort and stop the owned VM on timeout, unexpected model identity,
network activity, other-client access, failed monitoring, host memory pressure
or a request outside this exact empty-message scope. Record load time and
measured resource use, unload, and preserve logs without source content.

Only after that stage and the real worker handoff are qualified should the
separate three-call synthetic reasoning request be presented. The VM image,
Linux runtime artifact, supervisor and enforceable limits are not yet
available or verified, so this is a draft rather than an executable approval.

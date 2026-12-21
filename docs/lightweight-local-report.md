# Lightweight local report qualification

The experimental report identity is `qwen2.5-coder:1.5b`. The upstream model is Qwen2.5-Coder-1.5B-Instruct, GGUF Q4_K_M. The acquisition record binds a specific publisher revision and file. [Publisher tree](https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/tree/f86cb2c1fa58255f8052cc32aeede1b7482d4361)

| Artifact | Identity |
|---|---|
| Publisher revision | `f86cb2c1fa58255f8052cc32aeede1b7482d4361` |
| Publisher GGUF | `qwen2.5-coder-1.5b-instruct-q4_k_m.gguf`, 1,117,320,768 bytes |
| GGUF SHA-256 | `cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046` |
| Apache-2.0 LICENSE SHA-256 | `832dd9e00a68dd83b3c3fb9f5588dad7dcf337a0db50f7d9483f310cd292e92e` |
| Local Ollama tag manifest SHA-256 | `97fd77e1db82ce40a6047685997a082012e7bc777796eca154f368c86d81a526` |
| Local read-only media wrapper SHA-256 | `08ea04dd74c81b6c9f2a94a8b24a8c1a42465a70ede70e54d9ef14e87b6b8981` |

The tag manifest describes the local packaging of the verified GGUF with the retained Qwen chat template and the publisher license. The qualification media carries the publisher's license and model card. The ARM64 CPU runtime came from the previously verified Ollama 0.40.16 release. The guest independently checks its pinned media, manifest and blob digests. [License](https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/blob/f86cb2c1fa58255f8052cc32aeede1b7482d4361/LICENSE)

## Admission and execution boundary

Choose `--lightweight` explicitly when building the supervisor and running `evaluation/stage_b_headroom.py`. This profile allocates a 4 GiB offline VM with four virtual CPUs. The service cgroup caps aggregate memory at 3 GiB, CPU at three equivalents and tasks at 128, with zero swap. The service watchdog is 120 seconds and the outer VM deadline is 150 seconds. A model-free probe cannot attach the artifact disk.

The external admission check requires 5 GiB of raw free pages throughout 60 seconds, normal pressure at each reading and no increase in swapouts. The 5 GiB policy reserves the entire guest allocation plus 1 GiB for the host. The signed supervisor checks free pages and pressure again after pinning its immutable inputs and monitors pressure during operation. A subthreshold reading ends the attempt before launch. The existing 7B profile requires 8 GiB of raw free pages.

The GGUF declares 28 layers, two KV heads, 128 dimensions per head and a 32,768-token context limit. At the proposed 8,192-token context, estimated FP16 KV storage is 224 MiB (keys and values, one sequence). The full artifact occupies 1.041 GiB on disk. Assuming an additional 0.6–1.5 GiB of runtime buffers, the estimated service footprint is 1.86–2.76 GiB. Adding an estimated 0.5–1.0 GiB for the guest OS yields 2.36–3.76 GiB. These estimates require actual peak measurements during a separately approved load.

The frozen development cases used the embedded Qwen BPE vocabulary and merges over the local report request's ChatML representation. Offline counts were 570 tokens for `exact_function`, 735 for `ambiguous` and 388 for `no_evidence`. Each fits with 1,024 output tokens reserved. These counts describe the frozen inputs. Runtime accounting and diagnostic quality require genuine execution.

## Application integration

The test-only configuration `INVESTIGATION_REASONING_MODEL` binds the job to the model and manifest in `app/core/report_profiles.py`. Selection requires the existing signed reasoning supervisor enrollment. Preparation and worker execution validate the frozen request. Release checks the configured model, response kind and supervisor signature identity before dispatch. Each claim still requires a separate job-bound approval. Alembic 0028 extends the report provider/model persistence constraint for this one identity. The production report provider defaults to mock.

During lightweight qualification, the host gate denied the model-free guest admission. Signed supervisor builds, controlled protocol and application regressions can be verified independently. Live lightweight guest enforcement, daemon enumeration of the new tag, and live empty-residency and cleanup checks remain outstanding. Stage B requires those checks and a separate single-attempt approval.

On the 16 GiB qualification host, the final preflight recorded 143,245,312 free bytes, normal pressure (level 1), and a cumulative swapout count of 32,664. It exited at the first sample. The post-pinning check was never reached. The compiled lightweight protocol passed all five expected transitions against a disposable HTTP responder. The backend suite passed 1,948 tests with 56 skips, the affected selection passed 284, and the frontend passed 133. Fresh and populated disposable upgrades through 0028 passed Alembic drift checks.

## Model-free admission comparison

From `apps/api`, run `python -B -m evaluation.lightweight_admission_shadow NEW_DIRECTORY` for a passive trace. It creates a fresh private directory with one JSON record per sample and a paired summary. A successful exit means that the observer wrote its results. The observer has no VM launch path and supplies no authorization to the supervisor. The existing launcher still runs its own admission and post-pinning checks.

For the lightweight profile, the candidate requires verified raw free bytes plus additional **distinct, immediately reclaimable, clean file-cache bytes** to cover 4 GiB of guest RAM, 1 GiB of host reserve and an upper bound on host virtualization overhead. It gives all cache categories zero credit on the interfaces exercised. File-backed, inactive, speculative and purgeable populations do not provide the necessary intersection. The physical compressor footprint and wired memory are recorded separately. Apple's kernel source explicitly allows a page on the cleaned queue to be dirty; queue length alone cannot verify the credit. Mach also includes speculative pages in its free counter, making it unsafe to add that counter to the speculative population. [Apple XNU cleaned queue](https://github.com/apple-oss-distributions/xnu/blob/main/osfmk/vm/vm_resident.c) · [Apple Mach VM statistics definitions](https://github.com/apple-oss-distributions/xnu/blob/main/osfmk/mach/vm_statistics.h)

The shadow requires normal pressure and a stable cumulative swapout count across at least 60 seconds, and rejects missing measurements or sample gaps above two seconds. Counters from different system calls have slightly different observation times. An unqualified overhead bound prevents a positive candidate result. Whole-VM process RSS includes guest memory, and service cgroup counters omit other guest and host allocations. Subtracting the two does not isolate host overhead. Every result applies only to the pre-pinning window.

On December 14, 2026 the enforced gate exited 42 at 255,508,480 free bytes. The independent observer collected 60 complete samples over 60.383 seconds, with a maximum gap of 1.028 seconds. Raw free memory ranged from 159,825,920 to 272,465,920 bytes. File-backed memory ranged from 5,656,854,528 to 5,683,134,464 bytes and the cleaned queue read zero throughout. Pressure was normal at every sample and swapouts stayed at 16. Both policies denied the window. The guest never launched, so this comparison produced no post-pinning result, virtualization-overhead bound, workload peak, cgroup event counts or emergency-cleanup measurement. The candidate remains unqualified for adoption.

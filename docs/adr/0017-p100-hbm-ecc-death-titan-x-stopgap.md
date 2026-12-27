# ADR-0017 — P100 HBM2 ECC death: diagnosis and Titan X stopgap swap

* Status: Accepted
* Date: 2026-07-27
* Deciders: @bradrlaw (+ Copilot CLI)

## Context

The Tesla P100-16GB (idx0, bus01, sm_60) that served the `fast` / `fast-uncensored`
carve-out (ADR-0014) died from an **uncorrectable HBM2 memory failure**. The
symptoms first looked like a software/driver regression, so the diagnosis path is
worth recording — the failure mode wedges the *entire* NVIDIA stack, not just the
bad card.

UUID `GPU-d85ec299-860f-c3e8-1546-64c7d79a2b47`, board serial `0322417146308`.

### Symptoms (in the order they appeared)
1. `nvidia-smi dmon` / the fan-control and status-page pollers pegged a CPU core;
   system load climbed to ~7 and the box felt sluggish.
2. Every new `nvidia-smi` invocation hung in uninterruptible `D` state and stacked
   up; the status page showed the two V100s as "unavailable".
3. gpu-fan-control log: `power cap GPU0 -> 200W FAILED ... Unknown Error`;
   `power.draw` for idx0 read `[Unknown Error]` while temp/limit still read fine.
4. A monitoring `nvidia-smi` appeared to "respawn" — actually the timer-driven
   status-page poller re-launching, each instance hanging on the dead card.

### Root cause (confirmed via dmesg after a reboot)
```
Xid 62  — GPU microcontroller (µC) halt
Xid 48  — uncorrectable double-bit ECC error (DBE) in framebuffer, partition 1/1
Xid 171 — HBM, uncorrectable DRAM error in FBPA 1 subpartition 1
Xid 64  — Dynamic Page Retirement: FATAL, unable to retire page (0x3fdf5e)
Xid 154 — GPU recovery action changed None -> "GPU Reset Required"
```
The HBM2 took a double-bit error at a physical address the driver then **could not
retire** (retirement table full/failed), which halted the on-die microcontroller.
With the µC halted, NVML can no longer talk to the card: `power.draw` returns
`Unknown Error`, and because NVML holds a **global lock**, one wedged GPU makes
*every* `nvidia-smi` / `cuInit` on the system hang — hence the CPU spin, the load
climb, and the V100s appearing "unavailable" even though they were fine.

### Why it was NOT the driver / cooling (ruled out during triage)
* **Driver:** an unattended-upgrade on 2026-07-25 had bumped NVIDIA 580.159.03 →
  580.173.02, which looked like a smoking gun. But per-boot fan-control logs proved
  the P100 ran clean on 580.173.02 for two days (including the morning of the
  failure); "Unknown Error" first appeared only at a later reboot. Same driver
  before and after ⇒ not a software regression. (Auto-updates have since been
  disabled and the driver `apt-mark hold`ed regardless — see ADR-0040.)
* **Cooling:** our thermals were fine. The P100 never throttled — it settled
  ~70-75 °C at the 200 W cap with the pump-fan curve, ~15 °C under limit, and the
  fan was operating normally right up to the failure. (When physically pulled the
  card was quite hot to the touch, but that is post-mortem heat soak, not a cooling
  regression — the sensor/curve data show no thermal event.) This was a **silicon
  HBM failure**, not a thermal one.

### Why a reset couldn't fix it
`nvidia-smi -r -i 0` requires a live microcontroller to accept the reset. Xid 62
means the µC is already halted, so the reset itself hangs. The halted state lives
in-silicon and survives reboots, reseats, and full power-cuts — reseating the card
and re-seating every power connector changed nothing. The card is not recoverable.

## Decision

1. **Retire the P100** as failed hardware.
2. **Install a 12 GB GTX Titan X (Maxwell, sm_52)** into the same bus01 slot as a
   temporary stopgap so the server keeps three GPUs and the `fast` slot stays alive.
3. **Rebuild llama.cpp for the arch superset `52;60;61;70`** (was `60;70`) so the
   same binary still runs a future P100/V100 *and* the Maxwell Titan X. The prior
   working `60;70` build is preserved at
   `src/llama.cpp/build.bak-sm60_70-4f31eedb0-20260727/` for when a passive card
   returns.
4. **Repoint the `fast` slot** from the 16 GB Gemma-4-26B-A4B MoE to the dense
   **Gemma-4-12B** (Q4_K_XL, 32k ctx) so it fits the Titan X's 12 GB. The MoE
   block is preserved commented-out in `config/llama-swap.base.yaml` for restore.
   LiteLLM's `fast` entry is unchanged (same model id), so no gateway edit. The
   other two idx0 models (`fast-12b`, `fast-uncensored`) were likewise dropped
   from 128k ctx to 32k (128k OOMs on 12 GB).
   **The MTP speculative draft (`--spec-type draft-mtp`) was stripped from all
   three idx0 models** — it crashes on the Maxwell Titan X with a CUDA illegal
   memory access in `common_speculative_impl_draft_mtp::draft` (the draft context
   also fails to initialise: "Gemma4Assistant requires ctx_other to be set"). The
   crash only appears on a real completion request, not at model load / health
   check, which is why the initial `llama-bench` smoke test (no draft) missed it
   and the symptom was "GPU activity in Open WebUI but no output". Without the
   draft the models serve correctly (just slower decode). *Update 2026-12-27: MTP works on this card with
   Qwen4 on b13237, see the [ADR-0059](0059-small-uncensored-qwen4-heretic.md) addendum.*
5. **Adapt gpu-fan-control** for the Titan X: it cools itself with its own
   built-in fan (readable via `nvidia-smi fan.speed`, unlike the passive
   P100/V100 which report `N/A`) and does **not** use the chassis PUMP_FAN. So the
   idx0 zone is made **`monitor_only`**: the daemon logs the card's temp and its
   own fan duty (as `gpufan%`) but drives no chassis PWM, and hands the old P100
   pump-fan header (pwm1) back to BIOS auto at startup so we stop forcing an unused
   fan. The V100 zones are unchanged.

## Consequences

* Positive: server stays fully operational on three GPUs; `coding`+`chat` on the
  V100s are untouched; the `fast` slot still serves (12B on the Titan X:
  ~pp128 88 t/s / tg32 23 t/s, 12.2 GB VRAM). One binary now covers Maxwell→Volta.
* Negative / trade-offs: the Titan X is slower than the P100 was and only 12 GB, so
  `fast` dropped from the 26B MoE @ 128k ctx to a 12B dense @ 32k ctx. It is a
  consumer Maxwell card (no ECC, older, no ADR-0014 fp16 accuracy patch relevance).
  The `big` dual-V100 model lost its NCCL build during the rebuild (minor; single-
  GPU models unaffected) — revisit if `big` matters.
* Follow-ups / things to watch:
  - When a 16 GB+ passive card (another P100, or a V100) returns to idx0: restore
    the MoE `fast` block, revert the fan-zone label/curve, and optionally rebuild
    off `build.bak-sm60_70-...`. Re-enable NCCL if `big` is wanted.
  - Operational lesson: a single wedged GPU hangs the *whole* NVML stack. If
    `nvidia-smi` hangs and `power.draw` reads `Unknown Error` on one card, suspect
    that card's silicon (check dmesg for Xid 48/62/64/171/154) and physically pull
    it — don't chase drivers or the pollers.
  - Maxwell (sm_52) lesson: the `draft-mtp` speculative-decode path CUDA-faults on
    the Titan X, and only on a real request (load/health pass first). Validate a
    new GPU with an actual streaming completion through the router, not just
    `llama-bench` — a bench without the draft/serving path gives a false pass.

## Alternatives considered
* **RMA / repair the P100** — out of warranty, used Volta-era datacenter card;
  HBM is not field-serviceable. Rejected.
* **Run headless on two V100s only** — would drop the `fast` P100 carve-out
  entirely and leave idx0 empty; the Titan X was on hand and keeps the slot warm
  for testing. Rejected in favour of the stopgap.
* **Buy a replacement immediately** — the user may choose another P100 or a third
  V100 later; the stopgap + preserved build + preserved MoE config make that a
  clean swap-back without blocking on a purchase now.

## Addendum (2026-10-15) — `small-12b` removed for the stopgap

After the 2026-08-24 rename (`fast*` → `small*`), `small-12b` and `small` served the
same Gemma-4-12B GGUF with the same command (32k ctx, no MTP draft). The extra slot
only cost something:

- It was never in the llama-swap matrix vars, so its eviction behaviour against
  `small`/`small-uncensored` on idx0 was undefined.
- It added an id to every client list (LiteLLM, aichat, Copilot BYOK, eval runners)
  that served nothing different.

Decision: remove `small-12b` from the router, LiteLLM, and the client templates for
the rest of the stopgap.

Restore it when a 16 GB+ card returns to idx0 and `small` goes back to the 26B MoE,
since a dense >32k-ctx fallback is useful again then:

1. Take the last full block — 128k ctx, 12B MTP draft at `n_max=1`, `ttl: 600`. It is
   `fast-12b` in `git show 792ac46^:config/llama-swap.base.yaml`; rename it
   `small-12b`.
2. Add `f12: small-12b` to the matrix vars and make the idx0 slot `(f | fu | f12)` in
   every set.
3. Re-add its entries in `docker/litellm/config.yaml`,
   `config/aichat/config.example.yaml`, `scripts/copilot-byok.sh` and
   `scripts/eval-run-copilot.py`.

## Addendum (2026-10-15) — build script now matches decision 3 (audit C1)

`scripts/build-llama.sh` was never updated for decision 3. It still configured
`CMAKE_CUDA_ARCHITECTURES="60;70"` after deleting `build/`. The 2026-07-27
`52;60;61;70` build had been configured by hand. Rerunning the script would have
produced a binary with no sm_52 code, so every idx0 model on the Titan X would have
failed to load. llama-swap also had no binary at all while the build ran, and a
failed build would have left nothing to fall back to.

The owner chose to make the rebuild non-destructive:

- **Archs:** the script defaults to `52;60;61;70`. `ARCHS` overrides it, numbers only.
- **Staging:** it builds into `build.new/` with `CMAKE_BUILD_RPATH_USE_ORIGIN=ON`, so
  binaries find their libraries via `$ORIGIN` and the tree still works after a rename.
  The old build used an absolute RUNPATH into `build/bin`.
- **Checks before going live:** the new `llama-server --version` runs, `ldd` resolves
  every llama/ggml library from the new tree, and `cuobjdump --list-elf
  libggml-cuda.so` shows code for every arch in `ARCHS`. If any check fails, `build/`
  is left untouched.
- **Swap:** it renames `build/` to `build.prev-<commit>-<UTC time>/`, moves the new
  tree in, and re-checks. If the re-check fails it swaps back. Only the newest
  `build.prev-*` is kept; `build.bak-*` copies such as the `60;70` one above are never
  touched. Models that are already loaded keep running the old files until
  llama-swap next starts them.
- **P100 carveout (ADR-0014):** the script applies the patch if it's missing and stops
  if it no longer applies. `SKIP_P100_PATCH=1` builds without it, which is acceptable
  only while no P100 is installed.
- **Other changes:** the script no longer passes the deprecated no-op `LLAMA_CURL`,
  and it holds a `flock` so two runs can't share `build.new/`.

**Validation.**
- A mock harness passed 30 checks and killed all 11 mutants.
- A real run succeeded in 1 min 33 s (mostly ccache hits): same source (4f31eedb0 plus
  the carveout), code for sm_52/60/61/70, `$ORIGIN` RUNPATH, and the previous build
  kept as `build.prev-4f31eedb0-20261015T083322Z`.
- `llama-bench` with the 0.5B test model ran on the Titan X (compute capability 5.2)
  from the new tree: pp64 about 1888 t/s, tg16 about 185 t/s.

Note: the `build.bak-sm60_70-…` copy has an absolute RUNPATH into `build/bin`. Only
use it by renaming it to `build/`; run in place, it would load the live build's
libraries.

## Addendum (2026-10-15) — plan-build names idx0, not the P100 (audit C10)

The plan-build MCP tools (`docker/mcpo/plan_build_mcp.py`) were never updated for this
ADR. Their descriptions, refusal messages and output bylines still said `small` runs
"on the P100", and told callers to pass `caller_gpu="p100"`. Two labels were also stale
since the 2026-08-15 Qwen3.8 migration: `coding` said "Qwen3.6-27B" and `big` said
"Qwen3.6-27B BF16".

The owner chose names that don't depend on which card is in idx0, since that card has
changed once and will change again:

- **Token:** callers pass `caller_gpu="idx0"` (the slot in nvidia-smi / PCI order). The
  guard still accepts `p100` as an alias, so the existing Open WebUI system prompt and
  the installed `:9100` unit keep working unchanged. V100 callers of the `fast_*` tools
  still pass `v100`.
- **Defaults:** `PLAN_BUILD_SAFE_GPUS` is now `idx0,p100` (was `p100`),
  `PLAN_BUILD_FAST_SAFE_GPUS` is `idx0,p100,v100`, and `plan-build-mcp.service` sets
  `PLAN_BUILD_CALLER_GPU=idx0`.
- **Labels:** `small` is "Gemma-4-12B, idx0", `coding` "Qwen3.8-27B", `big` "Qwen3.8-27B
  UD-Q8_K_XL". `chat` and `coder-next` were already right.
- Refusal messages still don't list the accepted tokens, so a refused model isn't told
  what to retry with.

When `small` goes back to the 26B MoE, update `MODEL_LABELS["small"]` and the
`Gemma-4-12B` mentions in the tool docstrings.

**Validation.**
- A harness (stubbed LiteLLM) passed 166 checks: guard tokens for all 7 tools, env
  overrides, the service fallback with both `idx0` and `p100`, bylines matched against
  the model files in `config/llama-swap.base.yaml`, and no P100 / Qwen3.6-27B / BF16 in
  any tool description. The pre-fix file failed 119 checks; all 14 mutants were killed.
- Live through mcpo after a restart: the OpenAPI spec has no stale text; `idx0` and
  `p100` pass the guard on `make_plan`; `v100` and an empty value are refused; `v100`
  passes on `fast_make_plan`.
- The new script on a throwaway loopback HTTP port answered the same way with the
  service fallback set to `p100` and to `idx0`.

**Open WebUI runtime fix (same day, owner-approved).** Open WebUI's per-model settings
were still keyed to the pre-rename ids. The plan-build, ComfyUI and Server Mode tools,
plus the `caller_gpu="p100"` system prompt, sat on an orphaned `fast` entry. `small` had
no entry, so plan-build calls from `small` were refused. Fixed in the live database
through the Open WebUI API:
- created `small` from `fast`'s settings, with the system prompt now passing
  `caller_gpu="idx0"`;
- pointed the "Gemma4-comfyui prompts" preset at `small-uncensored` (it was based on
  `fast-uncensored`, which no longer exists);
- relabelled `coding` as "Coding (Qwen3.8-27B)";
- deleted the leftover `fast`, `fast-uncensored` and `chat-uncensored-q4` entries.

`small-uncensored` was left as the owner set it up. A copy of the full model table taken
before the change is kept outside the repo.

## Addendum 2026-12-14: `small` is Qwen4-35B-A3B with experts in RAM
`small` on the Titan X is now Qwen4-35B-A3B with all routed experts in host RAM (`--cpu-moe`): about
25 t/s against Gemma-4-12B's 19, at 128k ctx. See [ADR-0046](0046-small-qwen4-experts-in-ram.md).
That supersedes this ADR's plan to restore the Gemma-4-26B-A4B MoE when a 16 GB+ card returns. With
such a card, keep Qwen4 and move expert layers back onto the GPU instead. `small-uncensored`
is still Gemma-4-12B.

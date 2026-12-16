# Headless AI Server — Setup Notes & Plan

Personal headless AI server for development and AI workloads. Copilot CLI currently
runs directly on the box; eventually access will be via OpenAI-style API(s) only.

> **Design decisions** are recorded as ADRs in [`adr/`](adr/README.md).
> **Serving architecture** (topology, VRAM budget, routing table, rollout) is in
> [`architecture.md`](architecture.md).

Last updated: 2026-06-30

---

## Contents

- [1. Hardware](#1-hardware)
- [2. OS / Boot](#2-os--boot)
- [3. NVIDIA Driver — GOOD, keep it](#3-nvidia-driver--good-keep-it)
- [4. THE CUDA PROBLEM (primary task)](#4-the-cuda-problem-primary-task)
- [5. Per-GPU capability reality (drives model/engine choices)](#5-per-gpu-capability-reality-drives-modelengine-choices)
- [6. Inference engines — assessment](#6-inference-engines--assessment)
- [7. Strong recommendation: containerize the stack](#7-strong-recommendation-containerize-the-stack)
- [8. Intended workload split (user's plan — sound)](#8-intended-workload-split-users-plan--sound)
- [9. Additional considerations / things to verify](#9-additional-considerations--things-to-verify)
- [10. Proposed task order](#10-proposed-task-order)
- [Quick reference — current state (2026-10-15)](#quick-reference--current-state-2026-10-15)
- [Operator cheat-sheet — common commands](#operator-cheat-sheet--common-commands)
- [llama.cpp usage notes (learned during bring-up)](#llamacpp-usage-notes-learned-during-bring-up)
- [Benchmarks → see benchmarking.md](#benchmarks--see-benchmarkingmd)
- [GPU fan control (shroud fans) — runbook (2026-07-01)](#gpu-fan-control-shroud-fans--runbook-2026-07-01)
- [Phase 2 — llama-swap model router (2026-07-02)](#phase-2--llama-swap-model-router-2026-07-02)
- [Phase 2b — LiteLLM gateway (2026-07-02)](#phase-2b--litellm-gateway-2026-07-02)
- [GitHub Copilot CLI via BYOK (2026-07-02)](#github-copilot-cli-via-byok-2026-07-02)
- [Phase 3 — Open WebUI + SearXNG + mcpo (2026-07-02)](#phase-3--open-webui--searxng--mcpo-2026-07-02)
- [Phase 6 (partial) — ComfyUI generative media (2026-07-03)](#phase-6-partial--comfyui-generative-media-2026-07-03)
- [Personal-assistant gateways — OpenClaw + Hermes (2026-07-21)](#personal-assistant-gateways--openclaw--hermes-2026-07-21)
- [Network exposure & firewall (2026-07-07)](#network-exposure--firewall-2026-07-07)
- [Mounting /srv/ai over SMB (macOS / Windows) — 2026-09-13](#mounting-srvai-over-smb-macos--windows--2026-09-13)

## 1. Hardware

| Component    | Detail |
|--------------|--------|
| Motherboard  | MSI X99A XPOWER GAMING TITANIUM (MS-7A21; LGA2011-3, X99 chipset) |
| CPU          | Intel Core i7-6950X (10C/20T, Broadwell-E, 40 PCIe lanes, ~140W TDP) |
| RAM          | 128 GB |
| Storage      | **Boot/root:** Intel 2 TB SSD (NVMe, `/dev/nvme0n1`, PCIe slot 4) — `/`, ~1.1T. **Encrypted:** ADATA SU760 512 GB SATA (LUKS2 `aidata` → `/srv/ai/storage`, manual unlock) on SATA7. **Bulk (unsecured):** Seagate ST1000DM003 1 TB SATA (ext4 `aibulk` → `/srv/ai/storage-bulk`) on SATA8 — models & other large non-secret data |
| GPU 1        | NVIDIA Tesla V100-PCIE-32GB — slot 1 — compute cap **7.0** (Volta) |
| GPU 2        | NVIDIA Tesla V100-PCIE-32GB — slot 3 — compute cap **7.0** (Volta) |
| GPU 3        | NVIDIA GeForce GTX Titan X 12 GB — slot 6 — compute cap **5.2** (Maxwell). **Stopgap** since 2026-07-27: the Tesla P100-PCIE-16GB (cc 6.0) that held this slot died ([ADR-0017](adr/0017-p100-hbm-ecc-death-titan-x-stopgap.md)) |

### GPU enumeration (Linux, driver 580)
- `GPU 0` = **GTX Titan X** 12GB  (PCI 01:00.0) — stopgap; was the **P100** 16GB
- `GPU 1` = **V100** 32GB  (PCI 03:00.0)
- `GPU 2` = **V100** 32GB  (PCI 04:00.0)
- Total VRAM: 32 + 32 + 12 = **76 GB** (80 GB with the P100)

### Interconnect topology
- `nvidia-smi topo -m`: all pairs = **PHB** (PCIe via host bridge). **No NVLink**
  (these are PCIe V100s, not SXM2). Multi-GPU traffic crosses PCIe gen3 → the
  CPU host bridge. All GPUs currently negotiating **PCIe gen 3**.
- Implication: tensor parallelism across the two V100s is **PCIe-bandwidth bound**
  (no NVLink). Works, but inter-GPU comm is the bottleneck on long-context runs.

---

## 2. OS / Boot

- Primary OS: **Ubuntu 24.04.4 LTS**, kernel `6.8.0-124-generic`.
- Dual-boot with **Windows 11** (used to validate hardware: GPUs, fan control,
  LM Studio model tests on V100 + P100). System confirmed **stable under Windows**.
- Goal now: get the **Ubuntu** software stack correct.

### Installing Ubuntu + the NVIDIA driver from scratch

If you're reproducing this build on fresh hardware, start here before any of the
GPU/inference steps below. This box runs **Ubuntu Server 24.04 LTS** (headless).

1. **Install Ubuntu Server 24.04 LTS.** Download the ISO and follow Canonical's guide:
   - Download: <https://ubuntu.com/download/server>
   - Step-by-step tutorial (write USB → install → first boot):
     <https://ubuntu.com/tutorials/install-ubuntu-server>
   - During install, enable **OpenSSH server** for headless access; a minimal server
     install is fine (no desktop needed).

2. **Update the base system**, then reboot into the current kernel:
   ```bash
   sudo apt update && sudo apt full-upgrade -y
   sudo reboot
   ```

3. **Install the NVIDIA driver.** Use the Ubuntu-packaged driver (DKMS, auto-rebuilds
   on kernel updates). Full reference:
   <https://ubuntu.com/server/docs/nvidia-drivers-installation>
   ```bash
   ubuntu-drivers devices            # list recommended drivers for the detected GPUs
   sudo ubuntu-drivers install       # install the recommended driver, OR pin a version:
   sudo apt install -y nvidia-driver-580-server   # what this box runs (datacenter/headless)
   sudo reboot
   nvidia-smi                        # verify: all GPUs listed, driver 580.x
   ```
   Notes for this hardware:
   - Prefer the **`-server`** driver variant for headless Tesla cards (no desktop/X deps).
   - The driver is **decoupled from the CUDA toolkit** — install the driver here; the
     matching **CUDA 12.x** toolkit is handled separately in §4 (`scripts/install-cuda129.sh`).
   - Official NVIDIA driver downloads (if you need a version newer than Ubuntu ships):
     <https://www.nvidia.com/en-us/drivers/>

Everything from §3 onward assumes `nvidia-smi` works and all GPUs are detected.

---

## 3. NVIDIA Driver — GOOD, keep it

- Installed: **`nvidia-driver-580-server`**, DKMS. 580.159.03 at setup; 580.173.02 since an
  unattended upgrade on 2026-07-25. All 16 `*580-server*` packages are now `apt-mark hold`ed and
  automatic updates are off (ADR-0040); update the OS with "OS updates and kernel upgrades" below.
- `nvidia-smi` works; all 3 GPUs detected correctly.
- **Driver and CUDA toolkit are decoupled.** The 580 driver is CUDA-13-capable and
  is fully backward compatible with CUDA 12.x toolkits. **Do NOT touch the driver.**

---

## 4. THE CUDA PROBLEM (primary task)

### Root cause — confirmed
A previous (ChatGPT-guided) install put **CUDA Toolkit 13.3** on the system:
- `/usr/local/cuda` → `cuda-13` → `cuda-13.3`
- `nvcc` 13.3 on PATH
- ~40 `cuda-*-13-3` apt packages installed via the `cuda-keyring` repo.

**CUDA 13 dropped support for Pascal and Volta.** Verified empirically:
`nvcc --list-gpu-code` on 13.3 lists only `sm_75, sm_80, sm_86, sm_87, sm_88,
sm_89, sm_90, sm_100, sm_103, sm_110, sm_120, sm_121`.
Our GPUs were **`sm_60` (P100)** and **`sm_70` (V100)**; the Titan X stopgap that replaced the
P100 is **`sm_52`** → **not buildable** with CUDA 13.

### Required fix (done 2026-07-01: CUDA **12.9**, [ADR-0003](adr/0003-use-cuda-12.9-not-13.md))
1. **Cleanly remove all CUDA 13 toolkit packages** (leave the 580 driver intact).
2. **Install CUDA 12.x toolkit** (12.x still supports sm_52 + sm_60 + sm_70). The plan named
   **CUDA 12.6** (broad framework compatibility) or **12.8**; ADR-0003 chose **12.9**, installed
   by `scripts/install-cuda129.sh`. Avoid the `cuda` / `cuda-toolkit` *meta* package that drags
   in a driver — install the **versioned toolkit metapackage** (`cuda-toolkit-12-9`) **only**,
   so the 580 driver is untouched.
3. Fix `/usr/local/cuda` symlink → `cuda-12.x`; set `PATH`/`LD_LIBRARY_PATH`.
4. Install **cuDNN for CUDA 12.x** (needed by some frameworks).

### Clean-uninstall outline (to be scripted, run with sudo)
- `apt-get --purge remove 'cuda*13*' 'libcudnn*cuda-13*' 'nsight*' ...` (driver pkgs
  `*-580-server` must be **excluded** from removal).
- `apt-get autoremove --purge`
- Remove leftover `/usr/local/cuda-13*` dirs and stale symlink.
- Verify driver still intact: `nvidia-smi` + `dpkg -l '*nvidia*580*'`.

> Note: `nvcc` not strictly required for llama.cpp/vLLM **if** using containers
> (see §7), but a host CUDA 12.x toolkit is the simplest path for native builds.

---

## 5. Per-GPU capability reality (drives model/engine choices)

| Feature                         | P100 (sm_60) | V100 (sm_70) |
|---------------------------------|:------------:|:------------:|
| Tensor Cores                    | ❌ none      | ✅ (FP16)    |
| FP16 compute                    | ✅           | ✅           |
| **BF16**                        | ❌           | ❌           |
| FP8                             | ❌           | ❌           |
| FlashAttention-2 (needs sm_80+) | ❌           | ❌           |
| Marlin AWQ/GPTQ kernels (sm_80+)| ❌           | ❌           |

**Consequences:**
- **No bf16** on either card → bf16-distributed weights must be cast to **fp16**.
- **No FlashAttention-2 / FP8 / Marlin** → many "fast path" vLLM kernels are
  unavailable; fall back to xformers/standard attention and fp16 or older quant kernels.
- **P100 has no Tensor Cores at all** and is being dropped by modern serving stacks.
  Best driven by **llama.cpp** (excellent Pascal support) for embeddings/TTS/STT.

---

## 6. Inference engines — assessment

### llama.cpp  (already cloned at `/srv/ai/src/llama.cpp`)
- **Best Volta/Pascal support of any engine.** GGUF quants, multi-GPU split, and an
  OpenAI-compatible `llama-server`. Build with `scripts/build-llama.sh`: `-DGGML_CUDA=ON`
  and `CMAKE_CUDA_ARCHITECTURES="52;60;61;70"` (was `60;70` until the Titan X stopgap,
  ADR-0017).
- Good first validation target. Likely the **primary** engine for V100 coding models
  too (Q4/Q5/Q6 GGUF lets a ~70B model fit across 2×V100=64GB).

### vLLM — evaluated and ABANDONED (2026-07-18)

**Do not pursue vLLM on this hardware.** A spike confirmed vLLM *can* run on a V100
(sm_70) with a pinned old release (`vllm==0.6.6.post1` + `transformers==4.47.1`,
XFormers backend, fp16, ~90 tok/s smoke; TP=2 ~+12–35% over TP=1 on Qwen2.5-7B) — but
that release predates every model in the roster (`qwen35`, `qwen3next`, `qwen35moe`,
new gemma), and the newer vLLM that supports them needs the sm_80-only V1 attention
backend. Volta also has no int8/FP8 quant kernels, so vLLM is fp16-only here (a 27B
can't fit one card and "Q8" isn't a real path). Net: vLLM can't serve a single one of
our daily models. **llama.cpp + llama-swap is the sole serving engine** until an
sm_80+ GPU is added. Full rationale + benchmark evidence: ADR-0004. Spike venv and the
Qwen2.5-7B test model were removed.

---

## 7. Strong recommendation: containerize the stack

Use **Docker + NVIDIA Container Toolkit** and pin CUDA **per container**. Because the
580 driver already supports everything up to CUDA 13, containers with CUDA 12.x run
cleanly and you avoid host "CUDA version hell." This also makes the host CUDA cleanup
less fragile and engines independently upgradable.
(`/srv/ai/docker` already exists for this.)

---

## 8. Intended workload split (user's plan — sound)

- **P100 (16GB)** → smaller models: **embeddings, TTS, STT, agent routing.**
  (Dirs already scaffolded: `/srv/ai/tts`, `/srv/ai/whisper`, `/srv/ai/models`.)
- **2× V100 (32GB each)** → **primary coding models**, either one model per card, or
  **tensor-parallel across both** for larger/long-context coding models.
  - ⚠️ TP across V100s has **no NVLink** → PCIe-bound; benchmark TP=2 vs single-card.
  - ⚠️ **Do not** tensor-parallel across mismatched cards (V100 32GB + P100 16GB).

---

## 9. Additional considerations / things to verify

1. **Cooling (critical, headless):** V100/P100 PCIe cards are **passively cooled**
   (designed for server chassis airflow). In this desktop board they need **forced
   air** (blower shrouds / ducted fans). Confirm a Linux **fan-control** solution and
   thermal monitoring (`nvtop` is installed) — Windows fan control does **not** carry
   over. Watch for thermal throttling under sustained load.
2. **Power/PSU:** 2×V100 + P100 ≈ 750W GPU + ~140W CPU. Need a **1000W+** PSU and the
   correct **8-pin EPS (CPU-style)** GPU power connectors these Teslas use (not standard
   PCIe). Verify connectors/adapters and PSU headroom.
3. **Persistence mode:** enable `nvidia-smi -pm 1` (via `nvidia-persistenced`) for
   stable headless behavior and faster context init.
4. **Power caps (optional):** `nvidia-smi -pl <watts>` to cap per-GPU power for
   thermal/PSU headroom.
5. **P2P / IOMMU:** for multi-GPU P2P over PCIe, check `nvidia-smi topo -m` and whether
   **ACS** needs disabling (kernel `pcie_acs_override` / IOMMU off) for P2P to engage.
6. **Secure Boot:** if enabled, DKMS modules need signing. Driver already loads, so
   likely **off** — confirm.
7. **API gateway:** to expose one OpenAI-style endpoint over multiple backends
   (P100 embeddings + V100 coding), consider **LiteLLM** as a router/proxy — fits the
   "agent routing" goal. Plan systemd services + auth + reverse proxy.
8. **Storage layout:** three tiers — (a) **boot/root** on the 2TB NVMe (`/`, ~1.1T
   free); (b) **encrypted** ADATA SU760 (LUKS2 `aidata` → `/srv/ai/storage`, manual
   passphrase unlock via `scripts/storage-crypt.sh`, `noauto`) for secrets/private
   media; (c) **unsecured bulk** Seagate 1TB (ext4 `LABEL=aibulk` →
   `/srv/ai/storage-bulk`, fstab `defaults,nofail`) for model weights and other large
   non-secret data. **Gotcha (encrypted tier):** a container that bind-mounts `/srv/ai`
   (or any parent of `storage/`) with docker's default recursive bind gets its own copy
   of the unlocked volume, and `storage-crypt.sh lock` then can't close it. Use
   `bind: recursive: disabled`, as mcpo does; `sudo scripts/storage-crypt.sh status`
   lists any holder (ADR-0022 2026-10-16 addendum). Prefer `/srv/ai/storage-bulk` for
   big model downloads to keep `/`
   free. **Model cold-tier:** `/srv/ai/models/cold` is a symlink →
   `/srv/ai/storage-bulk/models` — hot/served model dirs stay directly under
   `/srv/ai/models/`; rarely-used, base-weight, or superseded-quant dirs (e.g. the plain
   `qwen3.6-27b/` BF16 + `Q4_K_M`/`UD-Q6_K_XL`/`UD-Q8_K_XL` quants, `pxq-fusion4/`,
   `qwen3.5-9b/`) live under `/srv/ai/models/cold/` on the 1TB. The non-MTP Qwen3.6 files
   (`cold/qwen3.6-27b/Qwen3.6-27B-Q6_K.gguf`, `cold/qwen3.6-35b-a3b/Qwen3.6-35B-A3B-UD-Q6_K.gguf`)
   are kept only for benchmark scripts (`power-cap-sweep.py`, `bench-qwen3.6-*.sh`, `pxq-bench.py`,
   `pxq-ppl-run.sh`), as are `cold/qwen3.6-27b-mtp/` (the pre-3.8 coding model,
   `mtp-scenario-bench.py`) and the pre-A/B `big` file `cold/qwen3.8-27b/Qwen3.8-27B-UD-Q6_K_XL.gguf`
   (`bench-qwen3.8-27b.sh`). `cold/qwen3.6-35b-a3b-mtp/` is the retired `chat` (UD-Q6_K + MTP + mmproj,
   replaced by Qwen4 on 2026-12-13, ADR-0042), kept for rollback and `mtp-bench.py`. Until 2026-10-15 the
   `agentic`/`heavy-coding` overlays pinned their parallel pools to them, so switching into
   those modes paid a multi-minute HDD load (heavy-coding: 2.5 min for `chat`, 3 min total)
   and `agentic` served the pre-3.8 coding model; the
   overlays now inherit the base NVMe files and only turn MTP off (ADR-0015 2026-10-15
   addendum). **Gotcha:** before moving a model file, check the mode overlays
   (`config/modes/*.yaml`) as well as `llama-swap.base.yaml` — an overlay *may* override a
   slot's `model:` (none do today). The benchmark/eval scripts hard-code paths too
   (`bench-*.sh`, `roster-gsm8k-eval.sh`, `*-bench.py`, `pxq-*`), so run
   `grep -rn '<dir-or-file>' config/ scripts/` first and update every hit in the same change.
   No served slot loads from `cold/` today (`coder-next` did until it was retired for `flash`,
   ADR-0044; its weights stay in `cold/qwen3-coder-next`); the served slots (`coding`+`chat`+`small`,
   `flash`, `chat-uncensored`, etc.) stay on the hot NVMe tier. The retired Qwen3.6
   `chat-uncensored-q6` weights moved to `cold/qwen3.6-35b-a3b` (ADR-0047).

---

## 10. Proposed task order

1. ✅ Verify driver healthy (done — 580-server, nvidia-smi OK).
2. ✅ **Clean-purge CUDA 13** toolkit (done 2026-06-30 via `scripts/purge-cuda13.sh`;
   64 pkgs removed, driver preserved, nvcc/`/usr/local/cuda*` gone, GPUs OK).
3. ✅ **Install CUDA 12.x** (done 2026-07-01 via `scripts/install-cuda129.sh`):
   CUDA 12.9.86 + cuDNN 9.23.2, `/usr/local/cuda`→`cuda-12.9`, driver preserved,
   nvcc targets sm_60+sm_70, end-to-end compile+run test passed on all 3 GPUs.
4. ✅ Build **llama.cpp** (done 2026-07-01 via `scripts/build-llama.sh`):
   clean CUDA build b9850/4f31eedb0, arch 60;70, LLAMA_CURL=ON, ccache on.
   Binaries in `/srv/ai/src/llama.cpp/build/bin/` (llama-server/cli/bench/embedding).
   Verified: detects all 3 GPUs; inference OK on V100 (~402 tg t/s) and P100
   (~233 tg t/s) with a 0.5B Q4_K_M test model.
   *(Rebuilt 2026-07-27 for archs `52;60;61;70` after the P100 died (ADR-0017). Since
   2026-10-15 the script builds into a staging folder before swapping; see "llama.cpp
   usage notes" below. **Updated 2026-10-22 to b11819 / `0693dbfb9`** ([ADR-0030](adr/0030-llama-cpp-b11819-update.md)):
   `coding` decode +17%, no flag changes. The b9850 build is kept as `build.b9850-golden/`.
   **Updated 2026-12-13 to b13237 / `e985837fb`** ([ADR-0043](adr/0043-llama-cpp-b13237-update.md)):
   needed for Qwen4; `chat`/`coder-next` prefill about 3-4x, no flag changes. The b11819 build is kept
   as `build.b11819-golden/`.)*
5. ✅ **Docker + NVIDIA Container Toolkit** (`scripts/install-docker-nvidia.sh`). llama.cpp
   stayed native; the CPU app tier runs in Docker Compose (ADR-0006).
6. ✅ Evaluated **vLLM** on the V100s: it runs, but the track was dropped 2026-07-18 (ADR-0004).
7. ✅ **LiteLLM** gateway on `:4000` (ADR-0007) in front of llama-swap; systemd services.
8. ✅ Cooling/fan control + power caps (`gpu-fan-control`, ADR-0009) and the power-cap
   sweeps below.

---

## Quick reference — current state (2026-10-15)
```
OS:      Ubuntu 24.04.4 LTS, kernel 6.8.0-136-generic
Driver:  nvidia-driver-580-server 580.173.02  (KEEP)
CUDA:    12.9.86 installed ✅ (cuDNN 9.23.2); /usr/local/cuda -> cuda-12.9
nvcc:    /usr/local/cuda/bin/nvcc → 12.9 (targets sm_50..sm_121 incl sm_52/sm_60/sm_70)
GPUs:    nvidia-smi order: 0=Titan X (stopgap, was P100)  1=V100  2=V100
         CUDA runtime order (fastest-first): 0=V100 1=V100 2=Titan X
         → set CUDA_DEVICE_ORDER=PCI_BUS_ID to align with nvidia-smi
NVLink:  none (all PHB / PCIe gen3)
gcc:     13.3.0
llama.cpp clone: /srv/ai/src/llama.cpp   (b13237 / e985837fb since 2026-12-13; before: b11819 / 0693dbfb9, b9850 / 4f31eedb0)
llama.cpp build: /srv/ai/src/llama.cpp/build/bin  (built by scripts/build-llama.sh)
llama.cpp fallback: /srv/ai/src/llama.cpp/build.b11819-golden  (previous build; ADR-0043), build.b9850-golden (ADR-0030)
docker:  29.6.1 + Compose v5.3.0, NVIDIA Container Toolkit 1.19.1 (CPU app tier)
```

## Operator cheat-sheet — common commands

Everyday commands the human operator runs from the box (SSH). Native services are
systemd units and need `sudo`; the Docker app tier runs as `brad` (in the `docker`
group) so it needs **no** sudo. Automation/agents cannot sudo — these are for you.

### Restart native services (systemd)
```bash
sudo systemctl restart llama-swap                    # model router (YAML auto-reloads; see note)
sudo systemctl restart gpu-fan-control               # fan curves + power caps
sudo systemctl restart comfyui-open comfyui-secure   # both ComfyUI instances
sudo systemctl restart comfyui-mcp                   # ComfyUI image/video MCP tools
sudo systemctl restart server-status                 # status service / OWUI banner / small keeper

systemctl status llama-swap --no-pager               # is it up?
journalctl -u llama-swap -e --no-pager               # recent logs
journalctl -u gpu-fan-control -f                     # follow live
```

### GPUs fail with "unknown error" after a crash (poisoned UVM)
If every *new* CUDA process fails with `ggml_cuda_init: failed to initialize CUDA: unknown
error` (llama-swap loads models on the CPU, torch sees 0 GPUs) after a GPU process segfaulted
or was SIGKILLed, reload `nvidia_uvm` instead of rebooting:
```bash
scripts/gpu-uvm-reset.sh --dry-run    # what it would stop and kill (no sudo needed)
sudo scripts/gpu-uvm-reset.sh         # stop GPU services, reload nvidia_uvm, check, restart
```
Everything on the GPUs is interrupted. It restarts only the always-on services that were
running (llama-swap, comfyui-open, comfyui-secure, ai-toolkit-ui) and lists the on-demand ones
it left stopped (comfyui-qwen, Fooocus, SwarmUI, InvokeAI): start those again from the status
page. If it ends with "Finished with problems", reboot.

### Restart the app tier (Docker Compose)
```bash
cd /srv/ai/docker
docker compose ps                                    # what's running
docker compose restart litellm                       # after editing litellm/config.yaml
docker compose restart open-webui
docker compose restart mcpo                          # after editing mcpo/config.json
docker compose up -d                                 # apply compose changes / start all
docker compose logs -f litellm                       # follow logs
```

### Common edits (what to change → how to apply)
| Change | Edit | Apply |
|--------|------|-------|
| Add/change a served model | `config/llama-swap.base.yaml` (model block **+** `matrix` set) **and** `docker/litellm/config.yaml` (matching `model_list` entry) | `scripts/llama-swap-mode.py set <current-mode>` to re-render the active `config/llama-swap.yaml` (llama-swap auto-reloads it); `docker compose restart litellm` |
| Always-on / preloaded model | `hooks.on_startup.preload` in `config/llama-swap.base.yaml` (or a mode's `preload:`) | re-render (`llama-swap-mode.py set <mode>`) then `sudo systemctl restart llama-swap` (boot preload only runs at process start) |
| Switch serving mode (daily / heavy-coding / agentic) | — | `scripts/llama-swap-mode.py set agentic` (no restart — renders `config/llama-swap.yaml`, `-watch-config` reloads, warms the mode's models). Or from a client via the [`llama-swap-mode` MCP](#llama-swap-mode-mcp-switch-serving-modes-from-a-client) (`set_mode`). `llama-swap-mode.py list` / `current` / `show <mode>` to inspect. |
| Add a serving mode | new `config/modes/<name>.yaml` overlay (`overrides` per-model `parallel`/`concurrencyLimit`/`ctx_size`, `preload`, `warm`) | `scripts/llama-swap-mode.py set <name>` |
| GPU power caps | `power_limits` in `scripts/gpu-fan-control.config.json` (or the status dashboard's per-GPU power dropdown) | none — the daemon re-reads it every `power_recheck_sec` (30 s) and applies it live; a raw `nvidia-smi -pl` is reverted on the next pass |
| GPU fan curves / `min_duty` / zones / `tach` / `stall_rpm` | `scripts/gpu-fan-control.config.json` | `sudo systemctl restart gpu-fan-control` (loaded only at startup; `sudo scripts/install-fan-service.sh` validates first, then restarts) |
| New ComfyUI image/video MCP tool | In ComfyUI, **Save As** `mcp/family/<name>` (open bridge, family + owner) or `mcp/owner/<name>` (secure bridge, owner only); either UI works, they share the user dir — ADR-0050 | none — the bridge exports it within ~15 s and restarts itself when the tool set changes; check the status page's **ComfyUI MCP tools** panel |
| Snapshot ComfyUI before a node-pack install | — | `scripts/comfyui-snapshot.sh` (captures venv pip freeze + custom_nodes git HEADs + a ComfyUI-Manager snapshot into `comfyui/backups/` (hidden on the SMB share, like every `backups` folder)); `scripts/comfyui-snapshot.sh --list` to list; restore via the Manager UI or `cm-cli.py restore-snapshot <STAMP>` |
| Model dropdown display names | Open WebUI → Admin → Settings → Models | stored in the OWUI DB, not the repo |
| Enable the OWUI status banner | `install -m 600 scripts/server-status.env.example scripts/server-status.env` (keeps the key private), set `OWUI_API_KEY` | `sudo systemctl restart server-status` |
| Status dashboard password | — | `python3 scripts/server-status-service.py --set-password` as `brad` (no sudo/restart; signs every browser out) — see [sign-in](#status-dashboard-sign-in-adr-0027) |

### Check state / warm the daily models
```bash
curl -s 127.0.0.1:9090/running | python3 -m json.tool     # loaded models
CUDA_DEVICE_ORDER=PCI_BUS_ID nvidia-smi                    # GPU util/VRAM/temp
curl -s 127.0.0.1:9095/status.json | python3 -m json.tool  # aggregated host+GPU+model status
curl -s 127.0.0.1:9095/history.json | python3 -m json.tool # time series behind the dashboard sparklines

# Warm the daily set after a restart (small preloads itself; coding+chat load on first hit):
for m in coding chat small; do
  curl -s 127.0.0.1:9090/v1/chat/completions -H 'content-type: application/json' \
    -d "{\"model\":\"$m\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}],\"max_tokens\":1}" >/dev/null
done
```

Unload all router models (frees all VRAM). The `small` keeper in `server-status` re-warms
`small` within ~60 s, so stop that service first if you need the GPUs to stay idle. Note the
LLMs are not the only thing holding the cards: the two **ComfyUI** instances keep a resident
CUDA context on the V100s, which pins them to P0 (max clocks, ~36–37 W each) even with no
inference. To reach the **true cold-idle baseline** (e.g. to measure no-load power draw), stop
ComfyUI too:
```bash
sudo systemctl stop server-status                          # pause the small keeper
curl -s -X POST 127.0.0.1:9090/api/models/unload -d '{}'   # unload every LLM
sudo systemctl stop comfyui-open comfyui-secure            # release the V100 CUDA contexts
CUDA_DEVICE_ORDER=PCI_BUS_ID nvidia-smi dmon -s put -c 15   # e.g. capture true idle draw
# restore:
sudo systemctl start comfyui-open comfyui-secure server-status
```
Leaving ComfyUI running is normal (image gen stays instant); just know the V100s won't
deep-idle until their CUDA context is gone.

### Status dashboard sign-in (ADR-0027)
The `server-status` dashboard (`http://<host>:9095/`) can stop/start services and change GPU
power caps, so it asks every browser to **sign in** with one shared password. It also blocks
cross-site requests: every `POST /actions/...` needs the session, a same-origin request and
the page's CSRF token. Set or change the password as `brad` (no sudo, no restart):
```bash
python3 /srv/ai/scripts/server-status-service.py --set-password
```
- **No password ⇒ nobody can sign in** (fails closed). `install-status-service.sh` prompts
  for one if it's missing.
- **Changing the password applies immediately and signs every browser out.** Restarting the
  service does too (sessions are in memory). Sessions also end after 12 h idle or 7 d total.
- **Lockout:** 5 wrong passwords from one IP ⇒ 429 for 15 min. Sign-ins are logged:
  `journalctl -u server-status | grep '\[auth\]'`.
- **No sign-in needed for read-only JSON from the host and containers.** That covers
  `/status.json`, `/history.json` and the chart PNGs (the `curl` lines above, and the Open
  WebUI status banner) — `STATUS_TRUSTED_READ_NETS`. From the LAN or Tailscale they need a
  session, like the page.
- **The `POST /actions/...` endpoints below are what the dashboard buttons call.** They can't
  be driven by a plain `curl` any more.
- **Plain HTTP:** the password crosses the LAN unencrypted (Tailscale traffic is encrypted),
  so don't reuse one from elsewhere.

### Dual-V100 for oversized ComfyUI models (component placement — future, not active)
> **Not active.** By the owner's decision of 2026-10-15, `comfyui-secure` runs on **one GPU**:
> `CUDA_VISIBLE_DEVICES=2`, no `--reserve-vram`. See the ADR-0013 2026-10-15 addendum. This
> section is the recipe for enabling dual-GPU placement later. ComfyUI-MultiGPU stays installed.

Some models don't fit one 32 GB V100 even quantized. The MiniMax-H3 reference-to-video
graph loads a **21.6 GB** int8 diffusion model **+** a **15 GB** Qwen3-VL text encoder **+**
~5 GB of VAEs — ~42 GB total. On one card ComfyUI evicts weights to CPU and streams them
back **every sampling step** (measured ~4 GB/s `rxpci` on the slow PCIe gen3 x8 bus), which
dominates wall-clock. The fix is to **place whole components on separate cards** (no model is
split — see the no-NVLink rule of thumb: split by component, never one model across cards).

To enable it, change `scripts/comfyui-secure.service` to `CUDA_VISIBLE_DEVICES=2,1`
(`CUDA_DEVICE_ORDER=PCI_BUS_ID` → `cuda:0` = idx2, `cuda:1` = idx1) and add `--reserve-vram 2`
(low, so the diffusion model stays fully resident on idx2), then reinstall the unit. The
[ComfyUI-MultiGPU](https://github.com/pollockjj/ComfyUI-MultiGPU) node pack adds a `device`
dropdown to the loaders. In the workflow:

| Loader | Swap to | device |
|--------|---------|--------|
| UNETLoader (diffusion) | `UNETLoaderMultiGPU` | `cuda:0` (idx2) |
| CLIPLoader (text encoder) | `CLIPLoaderMultiGPU` | `cuda:1` (idx1) |
| VAELoader (video + audio) | `VAELoaderMultiGPU` | `cuda:1` (idx1) |

This keeps the denoising loop 100% on idx2 with **no PCIe offload** (`rxpci` drops from
~4 GB/s to ~20 MB/s; idx2 goes fully compute-bound). Only a one-time text-encoder→sampler
handoff crosses the bus. Cards work **sequentially** (TE encodes, then idx2 denoises) — the
win is HBM capacity, not concurrent compute.

> **Pre-flight (manual recipe):** idx1 also serves LLMs and hosts `comfyui-open`. Before a
> dual-GPU run, free idx1: `sudo systemctl stop comfyui-open` and unload idx1's llama-swap
> models, then confirm `nvidia-smi` shows idx1 near-empty. Normal (non-MultiGPU) workflows
> are unaffected — they default to `cuda:0` (idx2) as before.

### Quiet-hours deep-idle window
The `server-status` service can run an optional overnight window that drops the box to the
true cold-idle floor (~73 W GPU vs ~103 W warm; see the README Power-usage tables). It acts
only at the window's two boundaries:
- **Window start:** it unloads the daily models and pauses the `small` keeper. It stops every
  running ComfyUI unit in `QUIET_COMFYUI_UNITS` (one `systemctl stop` per unit) and records
  which ones it stopped in `/srv/ai/var/status-service/quiet-comfyui-stopped`. Running
  managed creative tools (Fooocus/SwarmUI/InvokeAI) are stopped too. The V100s then fall out
  of P0.
- **During the window:** nothing is polled. An LLM request still loads its model on demand,
  and that model stays loaded until the window ends. ComfyUI stays stopped; use the
  dashboard's per-row **▶ Start** if you need it.
- **Window end:** it clears every instance's native-fp16 flag, then restarts **only the
  ComfyUI units it stopped**. On-demand `comfyui-qwen` and anything you had stopped yourself
  stay off (audit C7). It re-warms the daily set (`coding`, `chat`) and resumes the `small`
  keeper. Managed creative tools are not restarted.

The recorded list survives a `server-status` restart in the middle of the window. If the
service was down when the window ended, it does the restore when it next starts. A list
written before the last reboot is ignored, because the reboot already reset the units.
**Pausing** quiet hours from the dashboard while the box is idle runs the same window-end
restore immediately.

Disabled by default. To enable:
```bash
# 1) grant the service scoped rights to stop/start ComfyUI (runs as brad):
sudo install -m 0440 -o root -g root \
  scripts/server-status-comfyui.sudoers /etc/sudoers.d/server-status-comfyui
sudo visudo -cf /etc/sudoers.d/server-status-comfyui        # syntax check

# 2) turn it on in server-status.env (defaults: 02:00–09:00 local):
echo 'QUIET_HOURS_ENABLED=true' >> scripts/server-status.env  # + optional QUIET_* overrides
echo 'QUIET_TZ=America/New_York' >> scripts/server-status.env # if the machine clock is UTC
sudo systemctl restart server-status
```
> **Note:** the window is evaluated in `QUIET_TZ` (or system local time if unset). This box's
> clock is `Etc/UTC`, so set `QUIET_TZ` to your wall-clock zone or the window will be hours off.
The current mode is reported as `power_mode` (`active` / `deep-idle`) in
`curl -s 127.0.0.1:9095/status.json`. All `QUIET_*` knobs are documented in
`scripts/server-status.env.example`.

The dashboard's **Services** section gives every controllable row its own **▶ Start** /
**⏹ Stop** button in the **Action** column. For ComfyUI, `comfyui-open` and `comfyui-secure`
are listed as separate rows and can be started/stopped **independently**
(`POST /actions/comfyui?action=start|stop&unit=comfyui-open`) — handy for waking one
instance during the deep-idle window without SSHing in. Omitting `unit` controls all
configured units in one command (API back-compat; no button uses it). These reuse the scoped
sudoers rule and are gated by `STATUS_ACTIONS_ENABLED` (default `true`; set `false` to keep
the page read-only) and by the dashboard sign-in. The sudoers file allows the all-units
command and the single-unit commands. The buttons and quiet hours both use single-unit
commands; sudo matches the exact command line, so an arbitrary subset of units would be
refused.

#### ComfyUI native-fp16 toggle (`--fp16-unet`, per instance)

Each ComfyUI row carries a small **fp16** checkbox next to its Start/Stop button. Ticking it
launches that instance with `--fp16-unet`, which runs the UNet/DiT on the V100's fp16 tensor
cores instead of the fp32 fallback. On **MiniMax-H3 GGUF** models this is **~3.9×** faster
(35.3→9.2 s/it at 768²; native fp16 = `manual cast: None`) — but it needs the
`custom_nodes/minimax_h3_fp16_fix.py` node installed (`install-comfyui-instances.sh` deploys it
from `scripts/comfyui-minimax-h3-fp16-node.py`), or H3 renders come out **pure black**
from fp16 overflow (the fix keeps the 3 overflow-prone spots in fp32; it self-disables when
`--fp16-unet` is off). See the H3 fp16 section in `docs/benchmarking.md`.

**Qwen-Image-Edit** has the same problem and its own fix node,
`custom_nodes/qwen_image_fp16_fix.py` (deployed from `scripts/comfyui-qwen-image-fp16-node.py`,
ADR-0049). Without it, fp16 gives a black image. With it, a 1024² Edit-2509 + Lightning 4-step
render takes **18.7 s warm (25.9 s first run) vs 78–80 s** in the fp32 fallback (first runs), so
about 3–4× faster. Quality drift from fp32 is about the same as bf16's (PSNR 28.5 vs 30.9 dB).
fp8 safetensors and GGUF (Q8_0) weights both work.

**`--fp16-unet` is a per-instance flag that affects EVERY model on that ComfyUI instance** —
only MiniMax-H3 and Qwen-Image-Edit are validated here — so it is **off by default** and meant to
be flipped per-session (other models may still come out black in fp16):

- The checkbox is **editable only while the instance is stopped**. Once you start it, the
  flag is baked into the process args and the checkbox locks to show the live state (stop the
  instance to change it again). `POST /actions/comfyui-fp16?unit=comfyui-open&enabled=true`.
- The flag is stored as a tiny env file on **tmpfs** (`/run/comfyui-fp16/<label>.env`, read by
  the unit via `EnvironmentFile=-`), so it **auto-resets to off on every reboot** — native fp16
  never silently persists. Quiet-hours end also clears it before the nightly restart, so the
  daily instances always come back up in the safe fp32 mode.

One-time setup (units + tmpfs dir + service):
```bash
# 1) install the tmpfs runtime dir (default-off on boot):
sudo cp scripts/comfyui-fp16.tmpfiles /etc/tmpfiles.d/comfyui-fp16.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/comfyui-fp16.conf

# 2) install the updated units (add EnvironmentFile + $COMFYUI_EXTRA_ARGS):
sudo cp scripts/comfyui-open.service scripts/comfyui-secure.service /etc/systemd/system/
sudo systemctl daemon-reload

# 3) pick up the dashboard checkbox:
sudo systemctl restart server-status
```
The toggle needs no extra sudoers entry (the status service writes the `/run` file as its own
user); only Start/Stop go through the existing scoped rule.

#### On-demand Qwen-Image 2.1 instance (`comfyui-qwen`, :8190)
A **separate, self-contained, login-gated** ComfyUI **v0.37.2** instance runs the new
Qwen-Image 2.1 unified generate+edit model. It is isolated from the main tree
(v0.48.2 since 2026-12-13, ADR-0041) but **shares the model store**.
Full design + rationale in **ADR-0024**. Key facts:
- App tree `/srv/ai/comfyui-qwen`, venv `/srv/ai/venvs/comfyui-qwen` (**torch 2.8.0+cu128** —
  `comfy-kitchen` needs torch ≥ 2.7; torch 2.8's cu128 wheel still ships Volta sm_70 kernels,
  but 2.11+'s and PyPI's cu130 default don't, so don't let torch drift up here — see the
  [wheel table](optional-tools.md#which-torch-wheels-run-on-the-v100s-sm_70)).
- Pinned to **idx1 (V100 #1), shared with `comfyui-open`**; the `free_gpu` node evicts the
  idx1 LLM (`coding`) on generate but never warms it back (`FREE_GPU_RESTORE=` is empty).
  While this unit runs, `comfyui-open` still releases its own cached models when idle but
  doesn't warm `coding` back. Once this unit stops, `comfyui-open` warms `coding` back
  (`FREE_GPU_YIELD_TO`, audit C8). Don't render on both instances at once: each can need
  ~29 GB of the 32 GB card.
- **Login-gated** (ComfyUI-Login in `custom_nodes_qwen`); set the password on first visit to
  `:8190/login`. Shares `/srv/ai/comfyui/models` via `scripts/comfyui-qwen-extra-paths.yaml`;
  separate `output-qwen`/`input-qwen`/`temp-qwen`/user dir.
- **`--disable-dynamic-vram` is required** — ComfyUI 0.37's DynamicVRAM allocator OOMs on the
  WanVAE decode; classic offloading peaks ~29 GB (full bf16, 1024²) with headroom.
- Models (shared tree): `diffusion_models/qwen_image_2.1_bf16.safetensors`,
  `text_encoders/qwen3vl_8b_bf16.safetensors` (+ `qwen3vl_8b_int8_convrot.safetensors` kept as
  a VRAM-relief fallback), `vae/qwen_image_2.1_vae_bf16.safetensors`. In the UI, pick the bf16
  files in the template's model dropdowns.

One-time setup (owner sudo — agents cannot):
```bash
# 0) as brad, no sudo: make the login dirs private BEFORE the first start.
#    ComfyUI-Login would create them world-readable; its PASSWORD hash doubles
#    as the API bearer token and its plugin dir holds the session-signing key
#    (ADR-0013, 2026-10-15 addendum):
install -d -m 0700 /srv/ai/comfyui-qwen/login
chmod 700 /srv/ai/comfyui-qwen/custom_nodes_qwen/ComfyUI-Login
#    and copy in the free_gpu hook (install-comfyui-instances.sh refreshes it later):
install -m 0644 scripts/comfyui-free-gpu-node.py /srv/ai/comfyui-qwen/custom_nodes_qwen/free_gpu.py

# 1) install the on-demand unit (NOT enabled at boot — start it from the dashboard):
sudo cp scripts/comfyui-qwen.service /etc/systemd/system/
sudo systemctl daemon-reload

# 2) refresh the scoped sudoers so the dashboard/quiet-hours can start/stop it
#    (adds the 3-unit vector + a single-unit comfyui-qwen line):
sudo install -m 0440 -o root -g root \
  scripts/server-status-comfyui.sudoers /etc/sudoers.d/server-status-comfyui
sudo visudo -cf /etc/sudoers.d/server-status-comfyui        # syntax check

# 3) pick up the new COMFYUI_URLS + QUIET_COMFYUI_UNITS (adds the :8190 row/button):
sudo cp scripts/server-status.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl restart server-status

# 4) start it (or use the dashboard ▶ Start button on the comfyui-qwen row):
sudo systemctl start comfyui-qwen
```
First run: open `http://<host>:8190/login` (plain HTTP, no TLS on this port), set a password, then load a
**Qwen-Image 2.1** template (Templates → search "Qwen Image 2.1") and run a t2i / edit.

#### On-demand creative-tool services (Fooocus / SwarmUI / InvokeAI)
The optional image-gen tools each hold VRAM on a V100 while running and can OOM the
LLM/ComfyUI tiers if left up, so they are **not enabled at boot** — you start/stop them
per-service from the dashboard. Each row in the **Services** table gets its own
**▶ Start** / **⏹ Stop** button (`POST /actions/service?name=<Name>&action=start|stop`),
driven by `MANAGED_SERVICES` (default `Fooocus=fooocus,SwarmUI=swarmui,InvokeAI=invokeai`,
display-name→systemd-unit). Quiet hours also **stops** any that are still running when the
window begins (`QUIET_STOP_MANAGED=true`); it does **not** restart them at window end (they
stay opt-in). Because they're controlled one unit at a time, each needs its own line in the
sudoers file — the updated `server-status-comfyui.sudoers` already includes them.

One-time setup:
```bash
# 1) refresh the scoped sudoers rule (now covers fooocus/swarmui/invokeai too):
sudo install -m 0440 -o root -g root \
  scripts/server-status-comfyui.sudoers /etc/sudoers.d/server-status-comfyui
sudo visudo -cf /etc/sudoers.d/server-status-comfyui        # syntax check

# 2) make the creative tools default-OFF (don't auto-start at boot), and stop them now:
sudo systemctl disable --now fooocus swarmui invokeai

# 3) pick up the new dashboard buttons:
sudo systemctl restart server-status
```
After this they're launched only when you click **▶ Start** on the status page (first launch
of a tool can take a while if it downloads dependencies). Setting `STATUS_ACTIONS_ENABLED=false`
or clearing `MANAGED_SERVICES` hides the buttons.

### Monitor GPU temps & fan speeds
The fan daemon drives the shroud fans off **HBM memory** temp (`mtemp`), which on the
V100s runs ~15-20 °C hotter than the core and throttles at ~85 °C. The status page's GPU
table has a **Fan** column (duty % and tach rpm per GPU, red **STALL** when the stall alarm
holds a fan at 100 %, "own fan" for the self-cooled Titan X), read from the daemon's
`/run/gpu-fan-control/state.json`; a stalled fan or a stopped daemon also shows on the
summary line and turns the Open WebUI status banner amber.
```bash
# Easiest: follow the fan daemon's own log — it prints per-GPU temps, the fan duty %
# it applies and the tach rpm each tick (e.g. `c41/m40C->41%@7336rpm`; ` STALL` while
# the stall alarm holds that fan at 100%):
journalctl -u gpu-fan-control -f

# GPU power + core (gtemp) + HBM (mtemp) + clocks, refreshing:
CUDA_DEVICE_ORDER=PCI_BUS_ID nvidia-smi dmon -s put

# Combined view: GPU temps + actual shroud fan RPM (passive Teslas report no fan to
# nvidia-smi, so RPM comes from lm-sensors)
#   shroud map (corrected 2026-10-17, later same day): fan5+fan4 = BOTH on V100 idx2
#   (two-fan shroud; NOT idx1 -- the original bus-id/slot guess was wrong, corrected
#   by a direct causal test: unplugging the blower under load heated idx1, not idx2),
#   fan1 = blower on V100 idx1 (no tach, shows 0 rpm in sensors; pwm1 writes have been
#   proven to have ZERO effect on it -- the blower's speed is NOT software-controlled,
#   whatever it's doing is BIOS/EC-managed independent of this daemon)
watch -n2 'CUDA_DEVICE_ORDER=PCI_BUS_ID nvidia-smi \
  --query-gpu=index,name,temperature.gpu,temperature.memory,power.draw --format=csv,noheader; \
  echo "-- shroud fans (fan5+fan4=V100-idx2 shroud, fan1=V100-idx1 blower, uncontrolled) --"; \
  sensors | grep -E "fan[145]:"'
```

### Re-run benchmarks
`scripts/bench-models.sh` re-runs llama.cpp benchmarks for any subset of the served
models. The model registry (gguf path, GPU pinning, split mode) is read straight from the
live, rendered `config/llama-swap.yaml`, so it always matches what the router serves. No sudo needed.
```bash
scripts/bench-models.sh --list                 # show model names + GPU pinning
scripts/bench-models.sh                         # bench the daily set (coding chat small)
scripts/bench-models.sh coding chat big        # bench specific models by name
scripts/bench-models.sh --all                   # every model in the config
scripts/bench-models.sh --free coding           # unload llama-swap models first (avoid OOM)

# Tunables: -p prompt-toks  -n gen-toks  -r reps  -d "depths"  -o out-dir
scripts/bench-models.sh -p 512 -n 128 -d "0 8192 32768" coding
```
Results are written as Markdown to `models/bench-<timestamp>/results.md`. `llama-bench`
loads the model directly on its pinned GPU(s); if the router already has a model resident
there, pass `--free` (unloads all router models via the API, no sudo) or run when idle.

### Reboot into Windows (UEFI dual-boot)
This box is UEFI dual-boot: `Boot0000` = **Windows Boot Manager**, `Boot0004` =
**Ubuntu** (the default). Boot **once** into Windows, then it returns to Ubuntu on the
next restart automatically — `BootNext` is consumed after a single boot, so there is
nothing to undo:
```bash
efibootmgr | grep -i windows        # confirm the Windows entry number (Boot0000 here)
sudo efibootmgr --bootnext 0000     # one-shot: applies to the NEXT boot only
sudo systemctl reboot
```
To change the **permanent** boot order instead (e.g. Ubuntu first, Windows second):
```bash
sudo efibootmgr -o 0004,0000
```

### Reboot / shutdown the machine
```bash
sudo systemctl reboot
sudo systemctl poweroff
```

### OS updates and kernel upgrades (ADR-0040)
Automatic updates are **off** and the NVIDIA 580-server driver is **held**: an unattended driver bump
on 2026-07-25 left the loaded module and `nvidia-smi` on different versions until a reboot. Update by
hand in a planned window (monthly, or sooner for an exploited CVE). `scripts/os-update-check.sh` is
read-only and needs no sudo; stop at any `FAIL`.

1. **Refresh and check:** `sudo apt update`, then `scripts/os-update-check.sh pre`. It simulates
   `apt full-upgrade` and fails if a held driver package, another NVIDIA driver or a CUDA 13 toolkit
   would be touched. Read its WARN list (dkms, docker/containerd, container toolkit, cuDNN, removals).
2. **Fallback disk:** `sudo /srv/ai/scripts/backup-clone.sh sync` (ADR-0038), so the WD clone holds
   the pre-upgrade system.
3. **Quiesce GPUs:** let ComfyUI/agent jobs finish, then `curl -s 127.0.0.1:9090/unload`.
4. **Upgrade:** `sudo apt full-upgrade`. Held packages show as "kept back"; that is expected. A Docker
   upgrade restarts every container.
5. **Before rebooting:** `scripts/os-update-check.sh ready` must show the NVIDIA module built at the
   held version for the new kernel (DKMS runs during the install; on failure see
   `/var/lib/dkms/nvidia-srv/<ver>/build/make.log`). Never reboot into a kernel without it.
6. **Reboot right away:** `sudo systemctl reboot`. Don't leave a new driver/library or kernel sitting
   unbooted.
7. **After the reboot:**
   - `sudo /srv/ai/scripts/storage-crypt.sh unlock` (manual LUKS unlock; starts `comfyui-secure`).
   - `scripts/os-update-check.sh post` (module == userspace, 3 GPUs, fan daemon, services, containers).
   - `python3 scripts/llama-swap-mode.py set daily` to re-warm the models.
   - Check power caps and temps on the status page (`:9095`).
8. **Keep the old kernel** for a few days: no `sudo apt autoremove` until the new one has run cleanly.

**Rollback.** GRUB is hidden with a 0 s timeout (`GRUB_DEFAULT=0`), so there is no menu on a headless
boot. If the new kernel boots but the GPUs or a service fail, boot the old kernel from SSH:
`sudo grep -o "menuentry '[^']*'" /boot/grub/grub.cfg` to get the exact title, then set
`GRUB_DEFAULT="Advanced options for Ubuntu>Ubuntu, with Linux <old>-generic"` in
`/etc/default/grub`, `sudo update-grub`, reboot. Put it back to `0` once fixed. If the box doesn't
come back on the network at all: attach a console and hold `Esc` at boot for the GRUB menu, or pick
the WD clone in the UEFI boot menu. A driver change is a separate deliberate step: `apt-mark unhold`
the 580-server packages, upgrade them, re-hold, reboot immediately, then run the `post` check.

## llama.cpp usage notes (learned during bring-up)
- **Build:** `scripts/build-llama.sh` — clean build of archs `52;60;61;70` (ccache on).
  It is non-destructive:
  - It re-applies the P100 carveout patch (ADR-0014) if it's missing. If the patch no
    longer applies, the script stops; `SKIP_P100_PATCH=1` builds without it.
  - It builds into `build.new/` while the live `build/` keeps serving.
  - It checks that the new `llama-server` runs, loads its libraries from its own folder,
    and that `libggml-cuda.so` has code for every arch.
  - Only then does it rename `build/` to `build.prev-<commit>-<time>/` and put the new
    build in place. Only the newest `build.prev-*` is kept.

  Models that are already loaded keep the old binary until llama-swap next starts them.
  To roll back: `mv build build.bad && mv build.prev-<…> build`, then unload and re-warm
  (`curl 127.0.0.1:9090/unload && scripts/llama-swap-mode.py set daily`).
  `build.b9850-golden/` is a hand-made copy of the pre-2026-10-22 build that the script never
  touches (like `build.bak-*`); to fall all the way back to b9850, use
  `mv build build.bad && cp -a build.b9850-golden build` (copy, so the golden stays).
- **Updating llama.cpp:** don't pull straight into production. Fetch the new commit into a
  separate clone and build it there (`src/llama.cpp-<tag>`, archs `52;70` is enough), A/B it
  against the live build with the real `config/llama-swap.base.yaml` flags, and only then
  promote it: `git checkout -- ggml/src/ggml-cuda/common.cuh`, `git fetch`/`git merge --ff-only`
  in `src/llama.cpp`, rerun `scripts/build-llama.sh`. The 2026-10-22 update followed this
  path ([ADR-0030](adr/0030-llama-cpp-b11819-update.md), results in
  [benchmarking.md](benchmarking.md#llamacpp-update-b9850-to-b11819--ab-on-the-v100s-2026-10-22)),
  and so did the 2026-12-13 update to b13237 ([ADR-0043](adr/0043-llama-cpp-b13237-update.md),
  harness in `docs/data/llamacpp-b13237-ab-20261213/harness/`).
  The benchmark scripts take `LLAMA_SERVER_BIN` / `LLAMA_BENCH_BIN` so they can run against a
  build that isn't `build/`.
- **Version string:** since upstream's semantic-versioning change (#26839, 2026-08-12)
  `llama-server --version` prints `version: 0.7.0-dev (build 11819, commit 0693dbfb9)` instead
  of `version: 9850 (4f31eedb0)`. `build-llama.sh` reads both when it names the
  `build.prev-<commit>-<time>` folder.
- **GPU selection:** set `CUDA_DEVICE_ORDER=PCI_BUS_ID` so `CUDA_VISIBLE_DEVICES`
  indices match nvidia-smi (0=Titan X stopgap, 1/2=V100). Otherwise CUDA reorders V100s first.
- **`-hf` auto-download hits HTTP 401** (HF API now requires auth for the commit
  lookup). Workaround: download GGUFs directly via `curl` into `/srv/ai/models`
  and pass with `-m`, or configure an HF token later.
- **`llama-cli` waits at an interactive `>` prompt** in this headless/no-TTY env
  even with `-no-cnv` (looks like a hang, burns CPU). For scripted/non-interactive
  runs use **`llama-bench`** or **`llama-server`**; those exit cleanly.
- **Test model:** `/srv/ai/models/qwen2.5-0.5b-q4km.gguf` (0.5B, for smoke tests).

## Benchmarks → see [benchmarking.md](benchmarking.md)

All model performance benchmarks (single-stream `llama-bench` runs, the MoE and
coding-model comparisons, the tensor-parallel/multi-GPU reality check, the
context-window and `--ubatch-size` tuning, the Gemma-4 numbers) and the concurrency
/ `--parallel` throughput sweep now live in **[docs/benchmarking.md](benchmarking.md)**.

## GPU fan control (shroud fans) — runbook (2026-07-01)
Passive Tesla cards throttle under load (seen via `nvidia-smi dmon`). Shroud fans
are on the board's fan headers (Nuvoton NCT6792D, `nct6775` driver), which are
**voltage-mode** except CPUFAN1 (see [Fan headers](#fan-headers-voltage-mode-splitters-current-2026-10-16)).
Control = GPU temp (nvidia-smi) → header duty. See ADR-0009. Scripts in `/srv/ai/scripts/`:

1. **`sudo ./setup-fan-sensors.sh`** — installs lm-sensors, loads `nct6775`
   (adds `acpi_enforce_resources=lax` to GRUB if the chip won't bind → **reboot**,
   then re-run). Prints the exposed `pwmN` channels + fan RPMs.
2. **`sudo ./identify-fan.sh`** (GPUs idle) — pulses each `pwmN` low→high and shows which
   tach (`fanN_input`) responds and how fast it peaks (15k-class shroud fan / blower /
   case fan). Stops `gpu-fan-control` for the test and restarts it on exit; restores the
   previous modes. If a pwm's responding tach isn't the same-numbered `fanN`, it says
   which `"tach"` the zone needs.
3. Edit **`gpu-fan-control.config.json`** — set each zone's `pwm` to the channel
   found in step 2 (GPU idx: 0=Titan X stopgap (was P100), 1=V100, 2=V100). Curve = [tempC, duty%],
   min 35 %, 100 % at 70 °C. Optional per zone: `tach` / `stall_rpm` (see
   [Stall alarm](#fan-stall-alarm-2026-10-16)).
4. **`sudo ./install-fan-service.sh`** — validates the config (pwm channels, tach inputs
   and their current rpm, `stall_rpm`, power caps), installs + (re)starts
   `gpu-fan-control.service`. Logs: `journalctl -u gpu-fan-control -f`.

Daemon = `gpu-fan-control.py` (stdlib only). Fail-safe: forces fans to **100%** on
any error/`nvidia-smi` failure (including an `nvidia-smi` call that hangs > 15 s); hands
back to BIOS auto on clean stop.

**Config changes need a restart**, except `power_limits` (re-read every 30 s and applied
live — that's how the status page's power dropdown works). Curve, `min_duty`, zones,
`tach`, `stall_rpm`, `interval_sec`: `sudo systemctl restart gpu-fan-control`, or re-run
`sudo ./install-fan-service.sh`, which validates first.

### Fan wiring + curves (confirmed from Windows FanControl, 2026-07-01)
Fans: 40x28mm high-static-pressure. V100 fans 15k rpm max; P100 fan 6k rpm max
(quieter; idle on BIOS auto while the self-cooled Titan X stopgap holds idx0). Ambient 72-76 °F. CPU on Cooler Master block via CPU_FAN; case has
adequate airflow.

| GPU (nvidia-smi) | PCI bus | Card   | pwm channel | Idle→Load | Duty     |
|------------------|---------|--------|-------------|-----------|----------|
| GPU1             | 03      | V100   | **pwm5**    | 39→70 °C  | 35→100 % |
| GPU2             | 04      | V100   | **pwm4**    | 39→70 °C  | 35→100 % |
| GPU0             | 01      | Titan X (stopgap) | pwm1 → BIOS auto | — | monitor only |

Since 2026-07-27 the idx0 zone is `monitor_only`: the GTX Titan X cools itself with its own
blower (logged as `gpufan%`), so the daemon hands `pwm1`, the dead P100's fan, back to BIOS
auto. The P100 curve was 38→70 °C, 70→100 %; it is kept as `_restore_p100_curve` in the config
for when a passive card returns to idx0.

Curves are linear between idle and load temp (hold min below idle, 100% at/above
70 °C) — encoded in `gpu-fan-control.config.json`.

**pwm→GPU mapping was verified physically (2026-07-01) with
`verify-gpu-fan-mapping.sh`**, a forced-fan idle cross-test (drive one V100 fan to
MAX, the other to a floor, see which GPU cools). Result: **pwm5 cools GPU1, pwm4
cools GPU2** — the *opposite* of the initial `identify-fan.sh` guess. Lesson: watching
a fan's RPM track a GPU's temp under the running daemon is **circular** — it only
proves the daemon drives that pwm from that GPU, not which card the fan physically
sits on. Always confirm with the forced-fan cross-test. (`identify-fan.sh` is still
useful for pwm↔tach discovery and the shroud-fan/blower/case-fan classification.)

**Re-run it after any fan/shroud re-wiring:** `sudo scripts/verify-gpu-fan-mapping.sh`
(GPUs idle; ~2-3 min). It reads the zones from `gpu-fan-control.config.json` (hwmon found
by name), maxes each zone's fan in turn, and reports per zone whether the fan **responds**
(tach at floor vs max, using the zone's `tach` — flags a dead fan, a missing tach, or a fan
with no speed control, e.g. one on a SATA-powered PWM hub) and whether it physically cools
the GPU the config says (OK / MISMATCH). Exit 0 only if everything matches. It stops the
daemon for the test (and exits untouched if it won't stop) and aborts if a tested GPU's core
passes 70 °C or its HBM 80 °C (`ABORT_C` / `ABORT_HBM_C`), i.e. the GPUs weren't idle.

### Fan headers: voltage mode, splitters, current (2026-10-16)
From the board manual (MSI X99A XPOWER GAMING TITANIUM, MS-7A21, p48):

| Header | Pins | Control mode |
|---|---|---|
| CPUFAN1 | 4 | **PWM** (constant 12 V + PWM signal on pin 4) — the only PWM-mode header |
| SYSFAN1, PUMPFAN1, OPTFAN1, OPTFAN2 | 4 | **Voltage** (pin 2 = variable voltage, pin 4 not connected) |
| SYSFAN2, SYSFAN3 | 3 | **Voltage** |

The chip exposes only `pwm1`–`pwm5` for these 7 headers and the manual doesn't say which
header is which `pwmN` — map them with `identify-fan.sh` (and `verify-gpu-fan-mapping.sh`
for which GPU a fan cools). What follows for the shroud fans (all on voltage-mode headers):
- **The duty is a voltage.** A 3-pin fan or a blower *is* speed-controlled there. A 4-pin
  PWM fan works too: its PWM input floats (full duty) and the header voltage sets the speed.
  The manual's "a 3-pin fan runs at 100 %" warning applies to CPUFAN1 only.
- **Low duty may not START a fan.** 35 % ≈ 4.2 V keeps a spinning fan turning but may not
  start a stopped one (blowers especially). The [stall alarm](#fan-stall-alarm-2026-10-16)
  catches that and holds 100 % until it spins; if it keeps happening, raise that zone's
  `min_duty`.
- **No SATA/molex-powered PWM hub** on these headers: it feeds the fans 12 V and passes on
  only the PWM signal, which isn't there — the fans run 100 % permanently (safe, but loud
  and uncontrolled). Use a plain (passive) Y-splitter, a hub that follows the header
  *voltage*, or one header per fan.
- **Current.** MSI publishes no per-header rating for this board. Assume the common
  **1 A (12 W)** and keep the summed fan-label current of each header under it. A 15k-rpm
  40 mm fan is often 0.5–1.2 A and blowers can draw more, so check the labels: a pair that
  doesn't fit goes on two headers.
- **Two fans on one GPU:** with a Y-splitter only one tach (the splitter's tach leg) is
  read, so that fan is the one the stall alarm watches. With two headers, add a second zone
  for the same GPU (same curve, its own `pwm`/`tach`). Both fans then get the stall alarm.
  `verify-gpu-fan-mapping.sh` checks each of the two zones in turn; with only half the pair
  maxed per phase the margin is smaller, so use `SETTLE=90` if it reports INCONCLUSIVE.
- `pwmN_mode` is left alone. The BIOS sets it to match the board's wiring, and on the
  nct6792 the kernel can only change it for `pwm1` (`pwm2`–`pwm5` always read 1 = "PWM",
  whatever the header really does), so that value tells you nothing about the header.

### Fan stall alarm (2026-10-16)
Each driven zone watches its fan's tach: by default `fanN_input` for `pwmN`. Per-zone
config can override that with `"tach": "fanM_input"`, or set `"tach": null` for a fan with no
tach (or the non-tach leg of a Y-splitter). The threshold is `"stall_rpm"` (default 300;
0 = show the rpm with no alarm). A fan reading below `stall_rpm` for **3 ticks (~12 s)**
while its duty is **≥ 25 %** is **stalled**. The daemon then:
- logs `WARNING <zone>: fan STALLED ...`, holds that zone at **100 %** (which also kick-starts
  a fan that can't start at a low voltage), and marks the tick line ` STALL`;
- shows it on the status page (red **STALL** in the GPU table's Fan column, plus the summary
  line), and turns the Open WebUI status banner amber with "FAN STALL: <zone>";
- once the tach reads ≥ `stall_rpm` for 3 ticks, logs `fan stall cleared` and returns the zone
  to its curve (not latched). If it stalls again after every recovery, the fan can't start
  or keep running at `min_duty` on its voltage header: raise `min_duty`.

Below 25 % duty a fan may legitimately stop on a voltage header, so it isn't checked
there. A tach that can't be read is logged once, and the zone just has no rpm reading.
A bad `tach` only disables the alarm, and a bad `stall_rpm` (not an integer 0–20000) falls
back to 300; neither stops fan control. `install-fan-service.sh` rejects both, and two zones
on one `pwm`, and shows each tach's current rpm. If a tach reads below `stall_rpm` at
install time, it warns that the daemon will hold that zone at 100 %. Run
`journalctl -u gpu-fan-control | grep -i stall` to see the history. The daemon also counts
stall events since it started; hover the Fan cell to see the count.

### After re-wiring fans (checklist)
1. Case open: the summed fan-label current per header is ≤ 1 A (see above); no SATA PWM hub
   on a voltage header; note which header each GPU's fan(s) went on. Check by eye that the
   230 mm side fan (`OPTFAN2`; A23030-07CB-3MN-F1 / DF2303012SELN, corrected from an
   earlier "210mm"/`pwm3` logging -- `pwm3` is SYSFAN1/the idx1 blower, not this fan) spins:
   speed is set in BIOS Hardware Monitor, not the Linux daemon, so nothing alarms if it
   stops. At BIOS 100% it runs ~730 rpm, quiet relative to the other fans. Note its header
   and check in the BIOS whether that header shows an rpm; if it does, the fan has a speed
   sensor and whether it's reliably addressable from Linux needs rechecking.
2. After boot, with the GPUs idle: `sudo scripts/identify-fan.sh` → set each zone's `pwm` (and
   `tach` if it says so, or `null` for a fan without a tach).
3. `sudo scripts/install-fan-service.sh` (validates, shows each tach's rpm, restarts the
   daemon), then `sudo scripts/verify-gpu-fan-mapping.sh` (GPUs idle; every zone OK) and
   `sudo scripts/verify-gpu-state.sh`.
4. Watch the status page Fan column (or `journalctl -u gpu-fan-control -f`) for a few minutes:
   no STALL at idle (`min_duty`). Then A/B under load with `scripts/power-cap-sweep.py`
   and `scripts/gpu-dmon-load-capture.sh`.

### Fan noise test (2026-10-16)
To compare cooling setups by noise, record each condition with one mic in a fixed spot.
`scripts/fan-noise-analyze.py` turns the WAVs into levels, a room correction and tones, and
`scripts/fan-noise-sweep.py` adds a fixed-duty fan sweep. Levels are dBFS (relative to the
recorder), so recordings compare only with the **same mic, position and gain**. Keep all
three fixed between the before and after sessions.

**Recording (Audacity on the Mac).** Use 48 kHz, 32-bit float or 24-bit WAV; mono is fine.
Turn off anything that adapts: AGC, noise suppression, macOS voice isolation. Set the input
gain once, so the loudest condition (both V100s loaded) peaks below about −6 dBFS, then leave
it. Mark where the arm and mic are so the after-session matches. Record at least 60 s of
steady state per condition (the analysis drops 5 s at each end) and keep quiet. Say the
condition at the start of each take, or put it in the file name.

| Take | Machine | Notes |
|---|---|---|
| `room-start`, `room-end` | **off** | The NAS, disk arrays and the cage stay on: they're the room. Recorded at the start and end of the session; a change over 1 dB is flagged |
| `idle` | as configured, GPUs idle | 15+ min after the last load |
| `gpu1`, `gpu2`, `both` | one or both V100s loaded | the same load every session; record once the fans have settled (~10 min) |
| `sweep` | GPUs idle, `fan-noise-sweep.py` | ~11 min |

Two takes of each (`idle1=`, `idle2=` …) show how repeatable the numbers are.

The sweep needs the GPUs idle and the case closed. `sudo scripts/fan-noise-sweep.py --dry-run`
shows the schedule and checks the GPUs are ready. Then start recording and run
`sudo scripts/fan-noise-sweep.py --setup before-swap`. Press Enter when asked (that's t=0),
and stay quiet until it prints DONE. It writes a steps CSV and a samples CSV to
`docs/data/acoustic/`. While it runs:
- It stops `gpu-fan-control`. On any exit it puts the fans on BIOS auto and restarts the
  service, which takes them back (even if it wasn't running before).
- Before it touches anything, it starts a guard, the transient unit `fan-noise-sweep-guard`.
  The guard starts `gpu-fan-control` within about a second of the sweep dying, even by
  `kill -9` or the OOM killer. It also covers a hung sweep: the sweep refreshes a heartbeat
  file, `/run/fan-noise-sweep-<pid>.beat`, every second, and the guard fires once that's
  60 s old. If the sweep then resumes, it stops. A normal exit cancels the guard. If the
  service doesn't come back, the guard stays armed and starts it once more as the sweep exits.
- Only one sweep runs at a time. If the guard can't be started, or another sweep's guard is
  still running, the sweep refuses to start and changes nothing. With no sweep running,
  `sudo systemctl stop fan-noise-sweep-guard.service` clears a stale guard.
- It won't start unless every driven fan's GPU reports its core and HBM temperatures. For a
  card without a memory sensor, set `"hbm_temp": false` on its zone in
  `scripts/gpu-fan-control.config.json` (the fan daemon ignores that key).
- It aborts at 70 °C core or 80 °C HBM, or when `nvidia-smi` stops reporting a GPU's
  temperatures.
- Ctrl-C stops it cleanly, as do SIGTERM, SIGHUP and SIGQUIT; Ctrl-Z is ignored.

**Known gaps in the guard** (review of 2026-10-16; not fixed, because someone is at the
machine for the whole sweep). Each needs the sweep to die or hang first:
- The sweep doesn't watch the guard. If the sweep hangs for 60 s between starting the guard
  and stopping `gpu-fan-control`, the guard fires while the service still runs, so its start
  does nothing, and it exits. A sweep that then resumes runs unguarded; so does one whose
  guard is killed. The sweep still handles Ctrl-C, signals and errors itself; only a later
  `kill -9` or hang goes uncovered.
- When it fires, the guard runs one `systemctl --no-block start gpu-fan-control` and doesn't
  check the result: no retry, no BIOS-auto fallback. If the service doesn't start, the fans
  can stay at the sweep's last fixed duty.
- Nothing notices if the guard dies (OOM killer, an external stop), and `--collect` removes
  its unit.
- The heartbeat's age is wall-clock time, so a clock step can fire the guard early or late.

After a sweep, check that `gpu-fan-control` is running (the status page shows a fan alert
while it isn't); `sudo systemctl restart gpu-fan-control` fixes it. A possible fix: run the
guard as a Python mode of the script (`Type=notify`, `OOMScoreAdjust=-1000`) that watches
the sweep through a pidfd and the heartbeat's mtime on the monotonic clock. On firing it
removes the heartbeat and hands back as the sweep's own restore does: BIOS auto, restart,
check the service took the fans, retry. The sweep watches the guard's pidfd and heartbeat in
turn, including right after it stops the service.

**Files.** Copy the WAVs over SMB into `storage-bulk/acoustic/` on the `srv-ai` share. That
keeps them out of git and off the full root disk. The results go to `docs/data/acoustic/`;
they're small, so commit them.

**Analysis** (no sudo; the script re-runs itself in the comfyui venv):
```bash
cd /srv/ai/storage-bulk/acoustic
A=/srv/ai/scripts/fan-noise-analyze.py; OUT=/srv/ai/docs/data/acoustic; mkdir -p $OUT
$A --room room-start.wav --room room-end.wav idle=idle.wav gpu1=gpu1.wav gpu2=gpu2.wav \
   both=both.wav --csv $OUT/before.csv --plot $OUT/before.png
$A --room room-start.wav --steps $OUT/fan-sweep-before-swap-<UTC>.steps.csv sweep.wav \
   --csv $OUT/before-sweep.csv --plot $OUT/before-sweep.png
# after the change: the same again, writing after*.csv; then
$A --compare $OUT/before.csv $OUT/after.csv
```
Use the same labels (`LABEL=FILE`) in both sessions, because `--compare` matches rows by label.
Its `notes` column marks the side (A, B) whose row carries a note, such as a busy or stalled
step, clipping, an unsteady level, sweep drift or a sweep that stopped early. The notes are
listed under the table; those numbers may not be clean. A room file's notes (clipping, say)
go on the combined `room` row, so `--compare` lists them too.

**Reading it.**
- **LA90** is the A-weighted level exceeded 90 % of the time. It's the steady noise and
  ignores short sounds like a car or a disk seek, so compare LA90, not LAeq.
- **machine** is LA90 with the room subtracted. It's blank when under 3 dB above the room,
  because the two can't be separated: move the mic closer or record at a quieter time. At
  10+ dB above the room, the room barely matters.
- **delta** is machine minus the reference's (the first recording, or `--ref`). `~` marks
  the plain LA90 difference, used when one side is within 3 dB of the room: the real
  difference is at least that big.
- About 1 dB is the smallest difference you hear side by side. 3 dB is double the sound
  power, and 10 dB sounds about twice as loud.
- **Tones** (whine, hum) are rated by TNR, the dB a tone stands above the noise around it
  (ECMA-418-1). About −4 dB is just audible, and `PROMINENT` meets the standard's
  criterion. Prominent tones are listed first, then by how far each clears its criterion.
  Tags:
  - `7x GPU1 fan`: at 7× that fan's rotation rate, a blade tone. Sweep only, from the
    logged rpm.
  - `mains?`: a multiple of 60 Hz (hum, coil whine).
  - `room`: also there with the machine off.
  - `coarse FFT`: the window was too short to resolve a tone that low. ECMA-418-1 wants FFT
    lines under 1 % of the tone's frequency. The analysis uses 0.25 Hz lines on windows of
    18 s or more and coarser lines on shorter ones. The TNR is rough, and the tone is never
    called `PROMINENT`; record longer.

  Confirm tones by ear.
- **Sweep:** t=0 is found from the audio, and the script prints the match `r`. If it can't
  find it, pass `--offset SECONDS`: how far into the recording you pressed Enter. The drift
  check compares the lead-out with the lead-in at the same duty. Over 1 dB means the room or
  the mic changed, so redo the sweep; the CSV keeps it as a note on every step. A sweep that
  stopped early says so on its last step; without a lead-out there's no drift check. Steps
  flagged `busy` (a GPU job started) or `stalled` aren't clean. Recording notes such as
  clipping are copied to every step.
- `--cal-offset DB` reports dB SPL (SPL = dBFS + DB) for a calibrated mic such as a UMIK-1.

### Fan control drives off HBM MEMORY temp (2026-07-01)
The daemon controls each V100 zone on **max(core, memory)** temp, not core alone.
Reason: the V100's HBM2 `temperature.memory` runs ~15-20 °C HOTTER than the core and
is the throttle limiter (~85 °C). Controlling on core (64 °C ≈ 87% fan) let the HBM
cook. Now the fan pins 100% as memory climbs. (Cards without an HBM sensor, such as the P100
and the Titan X stopgap, report `temperature.memory`=N/A → core is used.) Log format: `c<core>/m<mem>C->duty%`.

**Physical cooling ceiling (important):** even at 100% fan (15k rpm) the 40 mm shroud
cannot dissipate a full 245 W memory-bound load — under `llama-bench -p 2048` (a
worst-case, memory-bandwidth-saturating prefill) the HBM plateaus at 85 °C and the
card SOFT-throttles itself to ~180 W / ~1130 MHz to hold that temp. This is safe
(within HBM2 spec) and expected for a passive Tesla + 40 mm fan. Normal inference/
serving (token-gen dominated, far lower sustained mem BW) should not reach this.
To ELIMINATE throttle under max load, cap power/clocks (historical, pre-daemon — power caps
are now owned by `gpu-fan-control`, which reverts a raw `-pl` within 30 s; see below):
  `sudo nvidia-smi -i 1 -pl 200`   (range 100-250 W; card self-limits ~180 W at 85 °C)
  or lock the graphics clock: `sudo nvidia-smi -i 1 -lgc <MHz>` (mem clock is fixed 877).
Enable `nvidia-smi -pm 1` (persistence) so caps survive. Tune per-card if desired.

### Power-cap sweep results + automatic caps at boot (2026-07-01)
`power-cap-sweep.sh` sweeps caps and benches prefill+decode, recording peak temps and
throughput. Results (2026-07-01; Qwen3.6-27B on V100s, Qwen3.5-9B Q8_0 on the P100, since dead):

> **Tool update (2026-10):** the sweep is now `scripts/power-cap-sweep.py` (the `.sh` is a
> back-compat shim). It sets each cap **through the daemon's config** (no sudo; the old raw
> `nvidia-smi -pl` was silently reverted by the 30 s reconcile), runs several GPUs in
> lockstep, records fan RPM/duty, throttle reasons and cool-down time, has a `--soak`
> steady-state phase, restores the original caps on exit, and writes CSVs to
> `docs/data/thermal/`. Cooling A/B example:
> `scripts/power-cap-sweep.py --gpus 1 2 --caps 175 225 250 --free --label <shroud-layout>`
> then `--caps 175 --soak 600`; swap the shrouds between cards and repeat.

| GPU | 250W | 200W | 175W | 150W | chosen |
|-----|------|------|------|------|--------|
| V100 GPU1 (idx1) | 85 °C | 85 °C | **84 °C** | 78 °C | **175W** |
| V100 GPU2 (idx2) | 86 °C | 85 °C | **83 °C** | 77 °C | **175W** |
| P100 (idx0) core | 66 °C* | 75 °C | 73 °C | 70 °C | **200W** |

*P100 250W's low reading is a cold-start artifact; it settles ~70-75 °C under sustained
load regardless of cap — **never throttles** (15 °C headroom). Both V100s peg 85 °C and
soft-throttle at ≥200W; **175W holds ~83-84 °C at ~91% decode throughput**. Decode is
HBM-bandwidth-bound (mem clock locked 877 MHz), so capping power costs mostly prefill,
little token-gen. P100 200W is a longevity/noise trim at ~0% throughput cost.

The idx0 200 W cap carried over to the Titan X stopgap. A 250 W sustained-load test on
2026-07-27 showed why that is fine: Maxwell GPU Boost holds an 83 °C target and self-trims to
~200 W / ~1126 MHz, so 200 W and 250 W converge (see `_power_limits_note` in the config).

**idx2 was raised to 225 W on 2026-10-19** (last 2026-10-19 addendum in
[ADR-0009](adr/0009-gpu-shroud-fan-control.md)): after the dual-40mm shroud rework, soak,
llama.cpp and ComfyUI tests showed idx2 holding 225 W sustained with peak HBM ≤ 80 °C (clear of
the ~85 °C soft-throttle line) for a ~10–18% real-workload speedup. **idx1 stays at 175 W**: it
still has the single blower cooler, so raise it only after its cooler matches idx2's shroud and
the same soak/perf sequence is re-run. The 175 W "chosen" cell for idx2 in the table above is
the original July choice.

**These caps are now applied automatically at boot** by the `gpu-fan-control` service via
a top-level `power_limits` object in `gpu-fan-control.config.json`:
```json
"power_limits": { "0": 200, "1": 175, "2": 225 }   // gpu_index: watts
```
`gpu-fan-control.py:reconcile_power_limits()` runs `nvidia-smi -i N -pm 1 -pl W` for each
entry (logged as `power cap GPUN 250W -> 175W`). A capping failure is **non-fatal** — the
fan daemon keeps running (airflow is the safety-critical function). To change caps, edit
`power_limits` in the config (or use the status dashboard's per-GPU power dropdown): the
daemon re-reads it every `power_recheck_sec` (30 s) and applies it live — no restart, no GPU
reset. A raw `nvidia-smi -pl` is reverted on the next pass, so benchmarks that sweep caps
must go through the config (`power-cap-sweep.py` / `comfyui-power-sweep.py` do).
`sudo install-fan-service.sh` validates the 50-400 W range at (re)install. Board limits:
V100 100-250 W, P100 125-250 W, Titan X 150-275 W.

**Boot/recovery self-heal (2026-07-14).** After a wall-power loss, a V100 (bus04/idx2)
"fell off the bus" (`NVRM: ... has fallen off the bus`; visible in `lspci` but not
`nvidia-smi`). A PCIe re-probe recovered it, but it came back at its default **250 W**
because the old `apply_power_limits()` ran only **once** at startup — when idx2 was still
absent — and never re-checked. The daemon now hardens both cold and warm starts so no
manual capping is needed:
- **`wait_for_gpus()`** — bounded startup wait until `nvidia-smi` reports
  `expected_gpu_count` (3) GPUs before capping, guarding the boot enumeration race.
- **`reconcile_power_limits()`** — idempotent, drift-only (queries live `power.limit`,
  fixes only what's wrong/missing); called at startup **and every `power_recheck_sec`
  (30 s)** in the main loop, so a GPU missing at boot or returning after a re-probe gets
  capped automatically. Fans already self-heal (loop re-queries temps each cycle).
- Config keys: `expected_gpu_count`, `gpu_wait_timeout_sec`, `power_recheck_sec`.

Recovering a fallen-off-the-bus card without a full reboot (needs root):
```bash
echo 1 | sudo tee /sys/bus/pci/devices/0000:04:00.0/remove
sudo sh -c 'echo 1 > /sys/bus/pci/rescan'
nvidia-smi -L                              # card should reappear
sudo systemctl restart gpu-fan-control     # (or just wait ≤30 s for auto-reconcile)
```
A **full cold power cycle** (PSU off ~30 s) clears the latched fault more reliably than a
warm reboot, which keeps standby power on the card. If it keeps recurring, reseat the PCIe
power cables and the card in its slot.

## Phase 2 — llama-swap model router (2026-07-02)

Native on-demand model router in front of `llama-server`, OpenAI-compatible. Binary
`/srv/ai/bin/llama-swap` (v234); config `/srv/ai/config/llama-swap.yaml`; systemd unit
`llama-swap.service` (binds `127.0.0.1:9090`, runs as `brad`, `-watch-config`).
Install/update: `sudo /srv/ai/scripts/install-llama-swap-service.sh`.

**Models / GPU map** (`CUDA_DEVICE_ORDER=PCI_BUS_ID`; idx0=Titan X stopgap (was P100), idx1/2=V100):

| model    | file                               | GPU(s)      | ctx   | VRAM   |
|----------|------------------------------------|-------------|-------|--------|
| `coding` | Qwen3.8-27B **Q6_K + MTP**         | idx1        | 163840 | ~30.7 GB (q8_0 KV, MTP self-spec) |
| `chat`   | Qwen4-35B-A3B **UD-Q4_K_XL + MTP** (Q8_0 engram in host RAM) | idx2 | 196608 | ~30.8 GB (q8_0 KV, MTP self-spec), effort low; alias `qwen4` |
| `big`    | Qwen3.8-27B **UD-Q8_K_XL + MTP** (split) | idx1+idx2   | 262144 | ~51 GB (23+28), f16 KV, ttl 300s |
| `small`   | **Qwen4-35B-A3B** UD-Q4_K_XL, routed experts in host RAM (`--cpu-moe`) | idx0 (Titan X) + RAM | 131072 | ~6.9 GB VRAM, always-on, `--reasoning-budget 0` (thinking off), no MTP (crashes on Maxwell). ~25 t/s decode, ~240 t/s prefill; shares `chat`'s weight files. Was Gemma-4-12B dense (32k) until 2026-12-14 (ADR-0046) |
| `chat-uncensored` | Qwen4-35B-A3B **Heretic v3 UD-Q4_K_XL + MTP** (shard 2 + engram + mmproj shared with `chat`) | idx1 | 196608 | ~30.8 GB, same flags as `chat`; evicts `coding` (set `qw`). Replaced the Qwen3.6 heretic Q6 `chat-uncensored-q6` 2026-12-14 (ADR-0047) |

The Gemma comparison slots `gemma-31b` (Gemma-4-31B) and `gemma-26b` (Gemma-4-26B-A4B MoE)
were retired 2026-12-13 (ADR-0045). The 31B weights moved to `models/cold/gemma-4-31b`; the 26B
MoE weights stay in `models/gemma-4-26b-a4b` for `small`'s return to a 16 GB+ idx0 card.

**Open WebUI display names.** The model-picker dropdown shows a friendly label per
model so the profile names aren't mixed up, set via **Admin Panel → Settings → Models →**
(edit each model's **Name**). This overrides *only* the display label — the API id stays
the short name (`chat`, `coding`, …) so the plan-build MCP tool, llama-swap routing, and all
`model=…` calls are unaffected. It persists in Open WebUI's DB (not in this repo). Mapping:

| API id (unchanged) | Open WebUI display name |
|--------------------|-------------------------|
| `coding`           | `coding (Qwen3.8-27B)` |
| `chat`             | `chat (Qwen4-35B-A3B MoE)` |
| `qwen4-high`       | `qwen4-high (chat, effort high)` |
| `big`              | `big (Qwen3.8-27B UD-Q8_K_XL)` |
| `flash`            | `flash (Qwen3.8-Flash-Next 125B MoE)` |
| `small`            | `small (Qwen4-35B-A3B, Titan X)` |
| `chat-uncensored`  | `chat-uncensored (Qwen4-35B-A3B Heretic v3)` |

(The `plan-build` MCP tool carries the same labels in its output bylines/param hints via its
`MODEL_LABELS` map — keep the two in sync if a model is swapped.)

**Routing = matrix (3 cards).** The idx0 slot `(f | fu)` (`small` or `small-uncensored`) is in
every set, so it's never evicted by V100 traffic and runs CONCURRENTLY with the V100 models.
V100 sets: `qq: c & h` (daily, heavy-coding and agentic), `qw: w & h` (`chat-uncensored` on idx1 + `chat`), `max: b` (big splits both V100s), `fn: fl` (flash on Strata, both
V100s; `cn` for coder-next was removed with it, ADR-0044). Verified 2026-07-02: coding(idx1)+chat(idx2)+small(P100) all co-resident; after the
2026-07-22 swap `small` (MoE) used ~15.3 GB on the P100 (was ~7.7 GB as the 12B). Since the
P100 died (2026-07-27) idx0 is the 12 GB Titan X stopgap. `small` was the dense 12B until
2026-12-14 and is now Qwen4-35B-A3B with its routed experts in host RAM (ADR-0046): ~6.9 GB at
128k, 9.1 GB with heavy-coding's 2 × 128k slots. `small` answers immediately (thinking off via
`--reasoning-budget 0`, which also ignores a per-request `reasoning_effort`).

**Gemma-4 note:** Gemma-4 is a **hybrid reasoning** model (thoughts land in `reasoning_content`).
`small` sets `--reasoning-budget 0` to skip thinking for snappy chat. The Gemma slots use QAT UD-Q4_K_XL (unsloth) — 4-bit quality
close to full precision. Our llama.cpp build (b13237; `LLM_ARCH_GEMMA4` has been there since at least b9850) supports them natively.

**Behavioural notes:** these are reasoning models — final answer is in `content`, chain-of-thought
in `reasoning_content`; budget `max_tokens` generously (≥512) or `content` returns empty with
`finish_reason: length`. `--jinja` is on (tool-calling chat template). API is default-allow on
localhost; auth is enforced at the LiteLLM gateway (next phase). Endpoints: `/v1/models`,
`/v1/chat/completions`, `/running`, `POST /api/models/unload`, web UI at `:9090`.

## Phase 2b — LiteLLM gateway (2026-07-02)

OpenAI/Anthropic-compatible gateway (container, hybrid ADR-0006) in front of the native
llama-swap router. Compose stack at `/srv/ai/docker/`; image `ghcr.io/berriai/litellm:v1.90.0`.
Start/stop: `cd /srv/ai/docker && docker compose up -d` / `down`. Auto-starts on boot
(`restart: unless-stopped` + docker enabled).

**Networking:** `network_mode: host` — reaches llama-swap on `127.0.0.1:9090` and exposes the
gateway on the host at `:4000`. (Bridge networking can't reach a localhost-bound host service,
hence host mode.) Config `docker/litellm/config.yaml` maps model names `coding`/`chat`/`big` to
`openai/<id>` at `api_base http://127.0.0.1:9090/v1`.

**Auth:** `master_key` from `LITELLM_MASTER_KEY` in `docker/.env` (gitignored; template in
`.env.example`). Clients send it as their OpenAI API key (`Authorization: Bearer sk-...`).
Requests without a key get 401. Verified 2026-07-02: `/v1/models` lists all three; full path
client→LiteLLM(:4000)→llama-swap(:9090)→llama-server returns correct output.

**Rotating the master key.** Put the new key (`sk-` plus random) in `docker/.env`, then
update the copies that hold it literally:
- `/srv/ai/hermes/config.yaml` (`model.api_key`) and `~/.config/aichat/config.yaml`.
- Open WebUI's connection key. Open WebUI stores it in its database (`openai.api_keys`),
  which wins over the `OPENAI_API_KEY` env var after the first start. Change it in
  Admin Panel → Settings → Connections. Or GET `/openai/config` and POST the whole body
  back to `/openai/config/update` with only the key changed.

Then restart what reads it:
- `docker compose up -d litellm open-webui mcpo openclaw` (they get it through compose
  `environment:`).
- `docker compose restart hermes`.
- `sudo systemctl restart plan-build-mcp` (it loads `docker/.env` only at start).

`copilot-byok.sh` and the other scripts read `docker/.env` on every run. Clients that
set `LITELLM_MASTER_KEY` themselves (pi on the Mac) need the new value. LiteLLM has no
database here, so the old key stops working when the container restarts; it then gets
the same 400 (`no_db_connection`) as any unknown key. Last rotated 2026-10-16
(ADR-0022, E8 addendum).

**Client setup** (Copilot CLI / VS Code / any OpenAI client):
- Base URL: `http://<server-or-tailscale-ip>:4000/v1`
- API key: the `LITELLM_MASTER_KEY`
- Models: `coding`, `chat`, `big`
Later phases add a reverse proxy + Tailscale-only binding; for now access over the trusted
network. `drop_params: true` and `request_timeout: 600` accommodate llama-server quirks and
cold model loads (~30-70s).

**Pre-call sanitizer (`docker/litellm/custom_hooks.py`):** llama.cpp's OpenAI endpoint
rejects any assistant message with neither a `content` key nor `tool_calls`
(`400 - Assistant message must contain either 'content' or 'tool_calls'!`). Agentic clients
(e.g. Copilot CLI BYOK) can persist a content-less assistant turn into their transcript when a
model errors mid-session — every later request then replays it and 400s the whole session. The
`callbacks: custom_hooks.proxy_handler_instance` hook gives such messages an empty-string
`content` (accepted by llama-server), so one bad turn no longer bricks a session and no context
is lost. Mounted read-only into the container; restart `litellm` after editing.

**Tool-schema sanitizer (same hook, 2026-10-15):** llama.cpp compiles tool-parameter and
`response_format` JSON schemas into a sampling grammar, and one incompatible keyword anywhere
400s the whole request. It rejects an unanchored `pattern` (`JSON schema conversion failed:
Pattern must start with '^' and end with '$'`) and a length/item bound big enough to become a
~2000-rule repetition (`Failed to initialize samplers: failed to parse grammar`; the llama-server
log says `number of repetitions exceeds sane defaults`). OpenClaw's owner-only `cron` tool, sent
for admin-scoped clients such as the Control UI, has both (`pattern "\S"`, `maxLength 65536`), so
every Control UI chat failed on the Qwen slots. The hook drops unanchored `pattern`s and any
`minLength`/`maxLength` (string types) or `minItems`/`maxItems` of 1000 or more. Measured
cutoffs: string `maxLength` 2000 and array `maxItems` 1999 (with `minItems` 0) already fail, so
1000 leaves margin.
Each distinct drop is logged once: `docker logs litellm 2>&1 | grep "dropped JSON-schema"`. The
grammar only gets looser; OpenClaw still validates every tool call against its own schema and
returns violations to the model as tool errors. Direct `:9090` callers are not covered. See the
ADR-0007 2026-10-15 addendum.

## GitHub Copilot CLI via BYOK (2026-07-02)

Copilot CLI supports OpenAI-compatible endpoints (BYOK). It points at the LiteLLM gateway.
Requirements (both verified through the full stack 2026-07-02): **tool calling** (Qwen3.6 +
`--jinja` → `finish_reason: tool_calls`) and **streaming** (SSE). Docs recommend a ≥128k context
window for best results; all of the models below meet that.

On the server just run `/srv/ai/scripts/copilot-byok.sh` (`COPILOT_MODEL=flash ...` to pick
the start model). From another machine (e.g. the Mac over Tailscale), copy the script and run:

    security add-generic-password -s aiserver-litellm -a "$USER" -w   # once; paste the LiteLLM key
    AISERVER_BASE_URL=http://<tailscale-ip>:4000/v1 COPILOT_MODEL=flash ./copilot-byok.sh

If the endpoint 404s, try the base URL without the trailing `/v1`.

### providers.json mode (default since 2026-11-19)

The script writes every local model to `$COPILOT_HOME/aiserver-providers.json` (0600; points
`COPILOT_PROVIDERS_CONFIG` at it) and starts `copilot --model aiserver/<model>`. `/model` then
lists and switches all local models (`aiserver/coding`, `aiserver/flash`, ...).

Why: on CLI **1.0.114** the legacy env vars (`COPILOT_PROVIDER_BASE_URL/TYPE/API_KEY` +
`COPILOT_MODEL`) are overridden by the account's managed `model` policy ("An
administrator-managed setting replaced model "flash" with "gpt-6.1-sol""); a providers.json
provider is not (verified on 1.0.107 and 1.0.114). The "Model catalog ownership cannot be
verified ... omitting model ID completions" line is a harmless warning in both modes.

- **Key:** the file holds an `apiKeyCommand`, never the key. Source order:
  `AISERVER_API_KEY_COMMAND`, then `COPILOT_PROVIDER_API_KEY` (exported, read via `printenv`),
  then `docker/.env` on the server, then the macOS keychain item `aiserver-litellm`, then
  Linux `secret-tool lookup service aiserver-litellm`.
- **Legacy:** `COPILOT_BYOK_LEGACY=1` keeps the old single-model env-var launch. The script
  falls back to it automatically when the CLI's help doesn't mention providers.json (the
  server's own 1.0.75 install). `COPILOT_BIN=<path>` picks a different CLI binary.
- Any other LiteLLM model id (e.g. `COPILOT_MODEL=v100-auto`) gets its own entry.

### Reasoning effort

The `/model` picker can't show effort levels for BYOK models (its Reasoning column shows "—"
whatever the providers.json entry says; tested `capabilities.supports.reasoningEffort`,
metadata and `modelId` variants), and `effortLevel` in settings is not sent for them. And
LiteLLM's `drop_params: true` silently strips `reasoning_effort` for our local models, so
every slot always ran at its server default (`coding`/`big` medium, `flash` high).

Now (hook `apply_reasoning_effort` in `docker/litellm/custom_hooks.py`):

- **Effort entries in `/model`:** each reasoning model also gets `<model>-<effort>` entries
  (`flash-low`, `coding-high`, `big-none`, ...; `chat-none` etc. for the on/off models). They
  send `<model>@<effort>` to LiteLLM, which strips the suffix and forwards the effort. The plain
  entry (`flash (effort high)`) keeps the server default. `none` turns thinking off.
- **`--reasoning-effort <level>`** at launch also works: the provider sends the header
  `X-AIServer-Reasoning: passthrough`, and only requests with that header keep a body
  `reasoning_effort`. Other clients (Open WebUI, Hermes, OpenClaw) still get the pinned
  defaults. Avoid `xhigh` on `coding`/`big` (40k+ reasoning tokens on codegen).
- The legacy mode maps `COPILOT_MODEL=flash-low` to `flash@low` as well.

### Per-model token budgets (`COPILOT_PROVIDER_MAX_*`)

`copilot-byok.sh` auto-sets the prompt/output token budgets per model. The governing rule:
llama.cpp's `--ctx-size` KV cache is **shared** between prompt and generation, so

> **`MAX_PROMPT_TOKENS` + `MAX_OUTPUT_TOKENS` ≤ ctx-size**, keeping ~15–20% headroom

for tokenizer drift (Copilot's count ≠ the model's) and the flash-attn compute buffer.
**Reasoning** models get a bigger output budget because their hidden thinking phase spends
output tokens; **non-thinking** models don't, so their output cap can be smaller.

| `COPILOT_MODEL` | ctx-size | reasoning | `MAX_PROMPT_TOKENS` | `MAX_OUTPUT_TOKENS` | prompt+output |
|-----------------|---------:|-----------|--------------------:|--------------------:|--------------:|
| `coding`     | 163840 | yes | 114688 | 32768 | 147456 (~16k spare) |
| `chat`       | 196608 | yes | 147456 | 32768 | 180224 (~16k spare) |
| `big`        | 262144 | yes | 163840 | 32768 | 196608 (~65k spare) |
| `flash`      | 524288 (Strata) | yes (effort high) | 262144 | 32768 | 294912 (prompt capped for prefill time) |
| `small`      | 131072 | **no** | 118784 |  8192 | 126976 (~4k spare; prefill ~240 t/s, ADR-0046) |
| `small-uncensored` | 32768 | yes | 20480 | 8192 | 28672 (~4k spare) |
| `chat-uncensored` | 196608 | yes | 147456 | 32768 | 180224 (~16k spare; same layout as `chat`, ADR-0047) |
| *(other)*    | — | — | 32768 | 8192 | conservative fallback |

Notes:
- These are **ceilings for reliability, not "always use the max"** — long prompts prefill
  slowly on a single V100 (~790 t/s ≈ 2–3 min for a 128k prefill) and quality degrades well
  before the ctx limit. For snappier `coding` turns, drop the prompt cap (e.g. `65536`).
- **`flash`** is the long-running agentic BYOK coder here (it replaced `coder-next` on
  2026-12-13, ADR-0044): Qwen3.8-Flash-Next 125B MoE on the Strata engine, reasoning (default
  effort high; the `flash-low`/`flash-medium` BYOK entries or `flash@low` cut thinking), 512K ctx, ~70-95 t/s decode.
  It splits across **both** V100s and **preempts `coding`+`chat`** (like `big`), with a ~90 s
  cold load. Strata gets no throughput gain from concurrent requests, but its conversation cache
  (4 slots of 16K+ tokens) keeps a main agent and a subagent from re-prefilling each other's
  prefix. Prefill is ~900 tok/s at depth, so the prompt cap stays at 262144.
- Any value exported in the environment overrides the per-model default, e.g.
  `COPILOT_MODEL=coding COPILOT_PROVIDER_MAX_PROMPT_TOKENS=65536 copilot-byok.sh`. In
  providers.json mode the override applies to the selected model and its effort entries.
- `flash` (not in the table): ctx 524288, prompt 262144 / output 32768. Prefill is ~900 tok/s
  at depth, so the prompt cap is kept well below ctx.

### Subagent model routing (GPU-tiered)

The goal: run each Copilot subagent on a *different* local model — and therefore a
different GPU — so the driver keeps reasoning while subagents work **in parallel**:

| GPU | Model | Role |
| --- | --- | --- |
| V100 idx1 | `coding` (default `COPILOT_MODEL`) | primary driver |
| V100 idx2 | `chat` | task/general subagent |
| idx0 (Titan X stopgap) | `small` (Qwen4-35B-A3B, experts in RAM, no thinking; Gemma-4-12B until 2026-12-14) | explore/search subagent (always warm) |

Because `small`/`chat` live on separate cards from the driver, subagents run with no
contention, no eviction, and (for `small`) zero cold-start (the status service's keeper
keeps `small` resident). All three route through LiteLLM `:4000` → llama-swap → the
right GPU, so no server-side change is needed — only the client picks the per-agent model.

**What works where (verified live 2026-07-18, CLI 1.0.71 / `@github/copilot-sdk@1.0.7`):**

1. **Env-var BYOK (`copilot-byok.sh` legacy mode) — single model only.** (The providers.json
   mode, 2026-11-19, registers every local model; whether `/agents` then lets subagents pick
   them is untested.) `copilot help providers`
   confirms the env-var path (`COPILOT_PROVIDER_BASE_URL` + `COPILOT_MODEL`) registers
   exactly one BYOK model, so the `/agents` picker can't offer `chat`/`small` to subagents.
   `SEARCH_SUBAGENT_MODEL=small` is set in the launcher but is **inert**: the search
   subagent is gated by the account flag `copilot_swe_agent_cli_search_subagent`, whose
   availability is **`off`** (server-only) — not reachable via env,
   `COPILOT_CLI_ENABLED_FEATURE_FLAGS`, or `/experimental`. Proven: a delegated explore
   left `small` at 0 tokens. Kept in the script so it auto-activates if GitHub flips the flag.

2. **Copilot SDK host — full GPU tiering, PROVEN.** A small `@github/copilot-sdk` program
   registers all local models via `onListModels` and pins per-agent models via
   `customAgents[].model`, all pointed at the singular LiteLLM provider (no GitHub auth
   needed). In a live PoC, an `explorer` subagent pinned to `chat` ran **81,778 tokens on
   V100 idx2** (idx2 pegged 70–94%) while the driver `coding` stayed on idx1 — event trace
   `subagent.started explorer chat` → `tool.execution_* chat` → `subagent.completed`. This
   is the sanctioned path for GPU-distributed local subagents; it's a scripted/headless
   surface, not the stock TUI. Minimal recipe:

   ```js
   import { CopilotClient, approveAll } from "@github/copilot-sdk";
   const client = new CopilotClient({ onListModels: () => localModels /* coding, chat, small */ });
   await client.start();
   const session = await client.createSession({
     model: "coding",
     provider: { type: "openai", baseUrl: "http://127.0.0.1:4000/v1", apiKey: LITELLM_MASTER_KEY },
     onPermissionRequest: approveAll,
     customAgents: [{ name: "explorer", description: "read-only code explorer",
                      tools: ["read_file","grep_search","file_search","shell"], model: "chat" }],
   });
   ```
   (The SDK also exposes an experimental multi-provider registry — `providers[]` +
   `models[]` with per-model `wireModel` — for mixing CAPI + several BYOK providers.)

3. **GitHub Copilot desktop app — WORKS for multi-model reviews (verified 2026-07-18).**
   Configure `coding`/`chat`/`small` as separate BYOK models in the app, then ask for a
   multi-model review (e.g. *"review the codebase using the `coding` model and the `chat`
   model"*). The app **does** fan out into parallel per-model review subagents — observed
   live: a `coding` reviewer ran on V100 idx1 and a `chat` reviewer on V100 idx2
   concurrently, then the driver compared both. (This contradicts an earlier assumption that
   the `copilot_cli_subagent_parallelism_prompts` flag blocks it — the app fanned out anyway.)

   **Two gotchas that will break it:**

   - **Exact lowercase model ids.** LiteLLM is case-sensitive: the driver once passed
     `model=Chat` and got `400 Invalid model name` (call `/v1/models` for the canonical ids:
     `coding`, `chat`, `small`, …). Name the BYOK models exactly as registered — all lowercase.
   - **Do NOT expose the `plan-build` MCP to a review/parallel session.** Its tools are
     **serial** (blocking `_chat` calls) and the heavy ones swap `big`/`flash` onto
     **both V100s**, evicting the `coding`/`chat` models the review subagents are running on
     (the idx0-only guard is bypassed by the HTTP service's `PLAN_BUILD_CALLER_GPU=idx0`
     fallback). Symptom seen live: one reviewer stalled at ~2k generated tokens while its
     model was evicted mid-flight. Disable the plan-build MCP for review sessions
     (`COPILOT_PLAN_BUILD_MCP=0` for the CLI launcher, or turn it off in the app's MCP/tools
     settings) — it's a plan→build code-gen tool, not a review tool.

   (`RUBBER_DUCK_AGENT` is `on` and auto-invokes a second-opinion reviewer, but
   `rubberDuckSelectModel` picks a **cross-family** reviewer — all-local BYOK models are one
   family, so it likely won't pair. Worth a quick `/experimental` test but not relied upon.)

**Bottom line:** per-subagent local models are **not** achievable through `copilot-byok.sh`
env-var BYOK alone (single model; providers.json mode is untested for this). Use either the **SDK host** (proven, deterministic
per-agent pinning) or the **desktop app's multi-model BYOK** (proven for parallel reviews —
mind the two gotchas above). For the desktop app, see the paste-ready global-instructions
mapping and multi-session parallelism recipe in **`docs/copilot-app-instructions.md`**.

### plan-build MCP over HTTP (for Copilot BYOK)

The in-house **plan-build** planner→coder pipeline (`docker/mcpo/plan_build_mcp.py`, see the
mcpo section below) is also exposed to the Copilot CLI as a **remote HTTP MCP server**, so a
client — including a Mac with no Python/`uv` — can use its tools with zero local dependencies.

- **Server:** native systemd service `scripts/plan-build-mcp.service` runs the *same* script
  with `PLAN_BUILD_TRANSPORT=streamable-http` on **`0.0.0.0:9100`** (endpoint `/mcp`), reusing
  the `comfyui-mcp` venv (it already has `mcp[cli]`). **No auth** (like `comfyui-mcp`) — LAN/
  Tailscale only. It reads `LITELLM_MASTER_KEY` from `docker/.env` via `EnvironmentFile`. The
  stdio path mcpo uses for Open WebUI is unchanged (transport defaults to stdio).
  Install (needs sudo): `sudo /srv/ai/scripts/install-plan-build-mcp-service.sh`
- **Client registration:** `copilot-byok.sh` auto-registers it (idempotent) via
  `copilot mcp add --transport http plan-build <url>`, deriving the URL from
  `AISERVER_BASE_URL` / `COPILOT_PROVIDER_BASE_URL` (same host, port 9100, `/mcp`). Override with
  `PLAN_BUILD_MCP_URL`/`PLAN_BUILD_MCP_PORT`, or opt out with `COPILOT_PLAN_BUILD_MCP=0`.
  Manual: `copilot mcp add --transport http plan-build http://<host-or-tailscale>:9100/mcp`.
- **`caller_gpu` over a shared endpoint:** the guard (see mcpo section) normally requires each
  call to report `caller_gpu` so a driver model can't evict itself. A shared HTTP service can't
  know each session's model, so the unit sets a service-wide default `PLAN_BUILD_CALLER_GPU=idx0`
  — i.e. it assumes clients drive the idx0 `small` chat model, letting `big`/`flash` swap
  onto the V100s without evicting the caller. **If a BYOK session instead drives a V100 model**
  (`coding`/`chat`/`big`/`flash`), use only the `fast_*` tools (they never evict the daily
  V100 set). Override the default with `PLAN_BUILD_CALLER_GPU` on the service.

### llama-swap-mode MCP (switch serving modes from a client)

The serving-mode switcher (`scripts/llama-swap-mode.py`, see ADR-0015) is also
exposed as an **HTTP MCP server** so a client — Open WebUI (via mcpo) or a Copilot
BYOK/CLI session — can list, inspect, and switch the active llama-swap mode
(`daily` / `heavy-coding` / …) without shelling into the box. Switching only
rewrites a few `--parallel` / `concurrencyLimit` knobs + the preload list in the
generated `config/llama-swap.yaml`; llama-swap's `-watch-config` reloads it, so
**no restart or sudo** is needed.

- **Tools** (source `docker/mcpo/llama_swap_mode_mcp.py`):
  - `list_modes` — available modes + which one is active.
  - `current_mode` — active mode + effective per-model config (parallel / ctx / ctx-per-slot / concurrencyLimit / gpus).
  - `show_mode <mode>` — preview the config a mode *would* produce (no change).
  - `set_mode <mode>` — render + activate a mode and warm its models (a large (re)load can take a few minutes; `MODE_SWITCH_TIMEOUT` default 900 s).
- **Server:** native systemd service `scripts/llama-swap-mode-mcp.service` runs the
  script with `MODE_MCP_TRANSPORT=streamable-http` on **`0.0.0.0:9120`** (endpoint
  `/mcp`), reusing the `comfyui-mcp` venv (it has `mcp`). It runs on the **host**
  (not in the mcpo container) because it edits `config/llama-swap.yaml` and calls
  llama-swap on `127.0.0.1:9090`. It invokes the switcher with the system Python
  (`MODE_SWITCH_PY=/usr/bin/python3`, which has PyYAML). **No auth** (like
  `comfyui-mcp` / `plan-build`) — LAN/Tailscale only. Ordered `After=llama-swap.service`
  so boot-time warms succeed. Install (needs sudo):
  `sudo /srv/ai/scripts/install-llama-swap-mode-mcp-service.sh`
- **Open WebUI** talks to it through **mcpo (OpenAPI), not the raw MCP port.** It is
  registered in `docker/mcpo/config.json` as a `streamable-http` server pointing at
  `http://host.docker.internal:9120/mcp`; mcpo re-exposes it as an OpenAPI tool.
  Add it as an **admin (global) tool server** in **Admin Panel → Settings → Integrations**:
  - **URL:** `http://mcpo:8000/llama-swap-mode` — the **mcpo proxy on `:8000`**, *not*
    `:9120/mcp` (that's the raw MCP endpoint, which OWUI can't speak). The Open WebUI
    **container** calls admin tool servers, so use the Docker DNS name. A host address
    (LAN IP, `aipcub.local`, Tailscale) is rejected by the firewall (ADR-0028). Only a
    *personal* tool server (user **Settings → Integrations**), which your **browser**
    calls, uses the host address your browser reaches Open WebUI by.
  - **Auth:** API key = `MCPO_API_KEY` from `docker/.env`.

  **Two gotchas:** (1) the host `:9120` service must be **running before mcpo (re)mounts
  the route** — mcpo only connects to an HTTP MCP backend at load and gives up if it's
  down (logs `Failed to create server 'llama-swap-mode'`), so after installing the
  service run `cd /srv/ai/docker && docker compose restart mcpo`. Verify with
  `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/llama-swap-mode/docs`
  (expect `200`). (2) mcpo runs **without** `--hot-reload` (dropped 2026-07-25, `baf8ac4`:
  its file watcher spun a CPU core on the read-only `/config` bind mount), so a
  config.json edit also needs `docker compose restart mcpo`. A plain `up -d` leaves an
  unchanged container running on the old inventory.
- **Copilot CLI / BYOK:** register the **raw MCP** endpoint (`:9120/mcp`) directly — it
  is **not** auto-added by `copilot-byok.sh`:
  `copilot mcp add --transport http llama-swap-mode http://<host-or-tailscale>:9120/mcp`
  (use the LAN IP or Tailscale name the client reaches the server by). Any other
  MCP-over-HTTP client connects to the same `:9120/mcp` endpoint.

### Headless-browser fetch MCP (`browser-fetch`, :9130) — Reddit and other fetch-blocked sites
- Reddit 403s plain HTTP clients from this host but serves a real Chromium. Tools (source `docker/mcpo/browser_fetch_mcp.py`):
  `browser_fetch(url, max_chars, wait_seconds, html)` and `reddit_search(query, subreddit, sort, time)`. CLI: `scripts/browser-fetch.py URL`.
- Native service `scripts/browser-fetch-mcp.service` on `0.0.0.0:9130/mcp`, venv `venvs/browser` (Playwright + `mcp<2`, Chromium in
  `venvs/browser/pw`). SSRF-guarded to public hosts. Install + firewall + restart steps: ADR-0034.
- Reaches clients via mcpo (`http://mcpo:8000/browser-fetch`) and Hermes (`mcp_servers` in `hermes/config.yaml`).
- **Chromium sandbox is on** (2026-11-23). Playwright defaults to `--no-sandbox`, and Ubuntu 24.04's
  `kernel.apparmor_restrict_unprivileged_userns=1` makes `chromium_sandbox=True` fail, so the installer loads
  `config/apparmor/srv-ai-playwright-chromium` (unconfined + `userns` for the Playwright Chromium binaries).
  Both launchers pass `chromium_sandbox=True`; `BF_CHROMIUM_SANDBOX=0` is an emergency override only. If the
  service logs "Chromium sandbox failed", the profile isn't loaded: re-run the installer. Check:
  `sudo aa-status | grep srv-ai-playwright` and no `--no-sandbox` in the chrome processes' `/proc/<pid>/cmdline`.
  After a Playwright upgrade, confirm the new binary paths still match the profile's glob.
- **Patch Chromium promptly.** Agents point it at arbitrary pages, so a browser bug is the main risk even
  with the sandbox. Update (no sudo; `venvs/browser` is a uv venv with no pip):
  `/srv/ai/venvs/comfyui/bin/uv pip install --python venvs/browser/bin/python -U playwright`, then
  `PLAYWRIGHT_BROWSERS_PATH=/srv/ai/venvs/browser/pw venvs/browser/bin/python -m playwright install chromium`
  (removes the old build), then `sudo systemctl restart browser-fetch-mcp`. Check the version with
  `venvs/browser/pw/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell --version`.
  2026-11-23: 1.64.1 / Chrome 156.0.8078.4 → 1.65.2 / Chrome 159.0.8154.6 for the exploited CVE-2026-125350
  (fixed in 157.0.8103.50).

### Model context-window / ubatch tuning → see [benchmarking.md](benchmarking.md)

The `coding` context-window sweep, the `--ubatch-size` prefill tuning, and the
Gemma-4 throughput + context/VRAM tables that set the current per-model
`--ctx-size` / `-ub` / KV-quant args now live in
**[docs/benchmarking.md](benchmarking.md)** (Single-stream engine benchmarks).

## Phase 3 — Open WebUI + SearXNG + mcpo (2026-07-02)

App-tier containers (compose `/srv/ai/docker/`), all pointing at the LiteLLM gateway.
Start/stop: `cd /srv/ai/docker && docker compose up -d` / `down`. Reboot-safe
(`restart: unless-stopped`). Shared bridge network `ai`; LiteLLM stays host-networked and
is reached from containers via `host.docker.internal:4000`.

| Service     | Image                              | Access                     | Purpose |
|-------------|------------------------------------|----------------------------|---------|
| open-webui  | ghcr.io/open-webui/open-webui:v0.11.0 | `http://<host>:3000`    | Family chat UI + accounts |
| searxng     | searxng/searxng:latest             | `127.0.0.1:8888` (debug)   | Private web search (JSON) |
| mcpo        | ghcr.io/open-webui/mcpo:main       | `0.0.0.0:8000` / `mcpo:8000` | MCP→OpenAPI proxy (ADR-0011) |

**Open WebUI:** backend `OPENAI_API_BASE_URL=http://host.docker.internal:4000/v1` with the
LiteLLM master key; sees `coding`/`chat`/`big`. First browser signup becomes **admin**; add
family accounts under Admin → Users. Web search is pre-wired (`ENABLE_WEB_SEARCH=true`,
`WEB_SEARCH_ENGINE=searxng`); enable it per-chat with the web/globe toggle. Data persists in
the `open-webui-data` volume.

**Uploaded-image GC (`open-webui-data/uploads/`):** Open WebUI (through at least v0.11)
never garbage-collects uploads — deleting a chat leaves the image on disk **and** its row in
`webui.db`'s `file` table, and it does **not** cascade-delete the `chat_file` join rows, so
those orphans (and dangling join rows) accumulate forever. `scripts/openwebui-prune-uploads.py`
(run inside the container via `scripts/openwebui-prune-uploads.sh`) finds `file` rows no longer
referenced by any **live** chat/knowledge/note — treating a join row whose parent chat is gone
as unreferenced — and deletes both the disk file and the DB rows. Safe by default (dry-run);
a `--min-age-days` grace (default 7) protects freshly-uploaded, not-yet-attached files.
Automated daily by `openwebui-prune-uploads.timer` (09:00 UTC ≈ owner's quiet hours). Manual:
`scripts/openwebui-prune-uploads.sh` (preview) / `--apply` (delete). NB: the big `cache/`
dir in the volume (embedding + whisper models, ~1 GB) is **not** user images — leave it.

**SearXNG:** `search/formats` includes `json` (required by Open WebUI). Secret injected from
`SEARXNG_SECRET` (settings.yml keeps the literal `ultrasecretkey` placeholder). Verified:
`/search?q=...&format=json` returns results.

- **Query URL:** in Open WebUI, Admin → Settings → Web Search → SearXNG Query URL
  must be `http://searxng:8080/search?q=<query>` (the internal address).
  - Open WebUI saves admin-UI settings in its DB, and the saved value overrides the
    compose `SEARXNG_QUERY_URL`.
  - `localhost:8888` is the host-only debug port; inside the `open-webui` container it is
    refused. That was the 2026-10-15 "web search doesn't work" report.
- **Engine rot:** scraper engines break, or get CAPTCHA'd or rate-limited, as sites change.
  When that happens, web search returns **nothing**, and Open WebUI shows no error.
  - On 2026-10-15 the 2026-07-02 image had zero working engines: Google returned 0
    results, DuckDuckGo and Startpage hit CAPTCHAs, and Brave returned 429.
  - Refreshing the image brought a working `google cse`. `settings.yml` also enables
    Bing and Yahoo as fallbacks.
  - Health check:
    `curl -s 'http://127.0.0.1:8888/search?q=test&format=json' | jq -c '[(.results|length), .unresponsive_engines]'`.
  - Fix when results dry up: `docker compose pull searxng && docker compose up -d searxng`.
- **Editing `settings.yml`:** the file is owned by the image's uid 977, so edit it through the
  container: `docker exec -i searxng sh -c 'cat > /etc/searxng/settings.yml' < new.yml`,
  then `docker compose restart searxng`.

**mcpo (MCP hosting):** inventory = `docker/mcpo/config.json` (`mcpServers`, Claude-Desktop
format), tracked in git; edits apply on `docker compose restart mcpo` (no `--hot-reload`, see
the gotchas above). Each server → authed OpenAPI route
`http://mcpo:8000/<name>` (docs at `/<name>/docs`), bearer `MCPO_API_KEY`. Ships `uvx`
(Python servers work; Node/`npx` needs a node-enabled image). Registered servers:
`time`, `fetch` (URL→markdown), `git` (inspect the ai-server repo) — all `uvx` — plus
`plan-build`, an in-house planner→coder pipeline (see below). Verified live, e.g.
`POST /time/get_current_time {"timezone":"America/New_York"}` → datetime;
`POST /fetch/fetch {"url":"https://example.com"}` → page markdown;
`POST /git/git_log {"repo_path":"/repos/ai-server"}` → commit history.
Published on `0.0.0.0:8000` (API-key protected) because Open WebUI fetches/validates tool
specs and the browser may too — the URL must be reachable from the client, not just the
open-webui backend.

_Least privilege (audit B5, ADR-0007 2026-10-15 addendum):_ mcpo runs as uid/gid **10001**
(no host account) with `no-new-privileges`. Container root ignores file modes, so a root
mcpo could read every brad-only secret under the `/srv/ai` mount; uid 10001 can't. It gets
only `MCPO_API_KEY` and `LITELLM_MASTER_KEY` through compose `environment:` (never
`env_file: ./.env`). The API key goes in through a python entrypoint rather than the command
line, where any host account could read it with `ps`. `HOME=/home/mcpo` is the `mcpo-home`
volume (uv cache), which the one-shot `mcpo-init` service chowns to 10001;
`docker compose up -d mcpo` runs it first. Check: `docker exec mcpo id` → `uid=10001`.

_git server notes:_ `/srv/ai` is bind-mounted **read-only** at `/repos/ai-server` (compose
mcpo `volumes`). Read ops (log/diff/status/show) work; `git_commit`/`git_add` fail by design
(`Read-only file system`) — no LLM-driven mutation of the real repo. The container user ≠
host owner (uid 1000), so the git server sets `safe.directory` via `GIT_CONFIG_*` env in
config.json (avoids git's "dubious ownership" error without writing host files). **Adding a
repo/volume mount requires `docker compose up -d --force-recreate mcpo`**. A restart only
re-reads config.json; new env/volumes need the container recreated.

_plan-build server (in-house planner→coder pipeline):_ source
`docker/mcpo/plan_build_mcp.py` (mounted at `/config`), launched with
`uv run --no-project --with mcp`, which runs it on the mcpo image's own Python env (it already
ships `mcp`). `--no-project` is required: mcpo's working dir `/app` is its own uv project, and
without the flag uv re-syncs mcpo's venv to a stale lockfile on every start (see config.json
`//_deps`). It exposes seven tools that call
the **LiteLLM gateway** and do the heavy lifting on the V100s while the `small` chat model
(idx0, never evicted) invokes them and relays output:
`make_plan` (a reasoning model — default `big` — writes a detailed plan),
`plan_and_build` (plan with `big`, then implement with `flash`), and
`fast_plan_and_build` (the interactive path: plan with `chat` + implement with `coding` — the
two daily V100 models that stay co-resident, so **no GPU swap**; may also be called from those
V100 models, not just `small`), `fast_make_plan` / `fast_implement_spec` (the plan-only /
implement-only halves of that fast path, using `chat` / `coding` respectively),
`implement_spec` (implement a given spec directly with `flash`, no planning), and
`reset_models` (the "done" call: warm the default V100 models — `coding`+`chat`,
`PLAN_BUILD_DEFAULT_MODELS` — back onto the cards, evicting any `big`/`flash` left
resident). Planner
(`big`/`chat`/`small`) and coder are overridable per call. Because `big` and `flash`
both need the two V100s, a `plan_and_build` call swaps `big` in (evicting coding+chat), then
`flash` in (evicting `big`, ~90 s load); `small` stays resident so the chat keeps responding. **So it
must only be called from an idx0-exclusive model** — a V100 caller (coding/chat/big) would
evict *itself* mid-call and break the conversation. The tool can't see its caller through the
MCP protocol, so it takes a **`caller_gpu`** arg the model reports (via its system prompt) and
refuses anything not idx0-exclusive (allowlist `PLAN_BUILD_SAFE_GPUS`, default `idx0,p100`;
`p100` is the pre-2026-10-15 value, kept as an alias for idx0 so older prompts still work —
the P100 itself died, ADR-0017). Enforce
it two ways: (1) in Open WebUI, enable this tool **only on the `small` model**; (2) add to the
`small` model's system prompt: _"When calling any plan-build tool, always pass
`caller_gpu="idx0"`."_ **This
needs container networking + the gateway key:** the mcpo service adds
`extra_hosts: host.docker.internal:host-gateway` (LiteLLM runs `network_mode: host` on
`:4000`) and passes `LITELLM_MASTER_KEY` in its `environment:`; mcpo passes
`{**os.environ, **cfg.env}` to the stdio child,
so `LITELLM_MASTER_KEY` reaches the tool via inherited env — **no secret in the git-tracked
config.json**. `big` planning can take several minutes (deep reasoning) plus GPU swaps;
`PLAN_BUILD_TIMEOUT` (default 1800s) bounds each HTTP call. Implementation calls get
`PLAN_BUILD_IMPL_MAX_TOKENS` (default 65536) because the coders reason before writing code;
a truncated plan or implementation is flagged in the output. Verified live 2026-12-13:
`implement_spec` on `flash` (cold load included) returned a 17 KB single-file CLI in 443 s
using 28.9k completion tokens (the old 8000-token cap would have cut it off mid-thinking).
The same script also serves these tools over **streamable-http on `:9100`** for the Copilot
CLI (`PLAN_BUILD_TRANSPORT=streamable-http`) — see [plan-build MCP over HTTP](#plan-build-mcp-over-http-for-copilot-byok).

To register in Open WebUI: **Admin Panel → Settings → Integrations** (global; the Open WebUI
container calls these) → URL **`http://mcpo:8000/<name>`** (e.g. `http://mcpo:8000/time`).
Use the Docker DNS name, never the host IP or hostname: container→host `:8000` is rejected by
the firewall (ADR-0028). A *personal* tool server (user **Settings → Integrations**) is called by
your **browser** instead, so there use `http://<host-ip>:8000/<name>` with the address your
browser uses for Open WebUI (LAN vs Tailscale).
Auth = Bearer `MCPO_API_KEY`. Gotchas: the Integrations row may not show a tool **count**
even when working (cosmetic); external tool servers do **not** appear in the `+` menu —
enable them per-chat via the **tools/🔧 icon next to `+`**; set the model's **Function
Calling = Native** (Workspace → Models → Advanced Params) for reliable invocation. Confirm
a call actually lands with `docker compose logs mcpo | grep 'Calling endpoint'`.
Coding harnesses (Copilot CLI, opencode, Claude Code) can also use the same MCP servers
natively over stdio (mcpo is only for HTTP/OpenAPI consumers).

**Secrets** (in `docker/.env`, gitignored; template `.env.example`): `WEBUI_SECRET_KEY`,
`SEARXNG_SECRET`, `MCPO_API_KEY`.

## Phase 6 (partial) — ComfyUI generative media (2026-07-03)

Headless **ComfyUI** for image generation, **native** (venv, ADR-0006) as a **burst V100**
workload (ADR-0010 — Pascal/P100 is too weak for SDXL/Flux). No X/display needed: it's a web
server on port **8188**; the canvas renders in your browser. Connect from a laptop over
LAN/Tailscale at `http://<host>:8188`.

**Layout**
- Repo: `/srv/ai/comfyui` (git clone of comfyanonymous/ComfyUI; **gitignored** like `src/`).
- Venv: `/srv/ai/venvs/comfyui` (Python 3.12). (Since 2026-12-13 the open/secure units run
  ComfyUI v0.48.2 from `/srv/ai/venvs/comfyui-048`, torch 2.8.0+cu128; this venv is the 0.30.1
  rollback venv. ADR-0041.) PyTorch **2.6.0+cu124** stock wheels — support
  V100 sm_70 (and P100 sm_60), so no custom build (unlike llama.cpp). Arch list = sm_50…sm_90.
- Models (`comfyui/models/checkpoints/`, gitignored): all-in-one checkpoints, loaded with the
  standard **Load Checkpoint** node:
  | file | ~size | use |
  |------|-------|-----|
  | `flux1-dev-fp8.safetensors` (Comfy-Org/flux1-dev, ungated) | 17 GB | FLUX.1-dev — quality |
  | `sd_xl_base_1.0.safetensors` (stabilityai, ungated) | 6.9 GB | SDXL base — speed |
  | `sd_xl_refiner_1.0.safetensors` (stabilityai, ungated) | 6.1 GB | SDXL refiner (optional 2nd pass) |

**Env-setup gotchas (Ubuntu 24.04 headless):**
- `python3.12-venv` is **not installed** → create the venv with `python3 -m venv --without-pip`
  then bootstrap pip via `get-pip.py` (same trick as the `hf` venv).
- ComfyUI's `comfy_kitchen`/Triton backend **JIT-compiles a CUDA helper at import** and needs
  the Python dev headers → **`sudo apt install python3.12-dev`** (provides `Python.h`), else
  startup dies with `fatal error: Python.h: No such file or directory`. `gcc` + `libcuda.so`
  are already present.

**Service** (`scripts/comfyui.service`, install via `sudo scripts/install-comfyui-service.sh`):
native systemd unit, `User=brad`, `CUDA_DEVICE_ORDER=PCI_BUS_ID`, pinned to **`CUDA_VISIBLE_DEVICES=1`**
(V100 #1). Installed but **not enabled at boot** (burst). `--listen 0.0.0.0 --port 8188`
exposes the UI on LAN/Tailscale — **ComfyUI has no auth**, so keep it on the private/Tailscale
network only. Start/stop: `sudo systemctl start|stop comfyui`.

**Auto-free the GPU (no manual step, keeps chat loaded).** A tiny ComfyUI server hook —
`scripts/comfyui-free-gpu-node.py`, installed to `comfyui/custom_nodes/free_gpu.py` (shared by
`comfyui-open`/`comfyui-secure`) and `comfyui-qwen/custom_nodes_qwen/free_gpu.py`; both copies are
refreshed by `install-comfyui-instances.sh` and take effect on each instance's next start — adds an
aiohttp middleware that, on **POST `/prompt`** (i.e. when someone clicks **Queue**), frees the
GPU that instance needs, then runs the generation. `comfyui-open` and `comfyui-qwen` are pinned to
**idx1 (the `coding` card)** and `comfyui-secure` to **idx2 (the `chat` card)**, so each instance's
hook unloads **only** the model(s) squatting on its card via llama-swap's per-model endpoint
(`POST /api/models/unload/<model>`). The idx1 instances keep `chat` (idx2) and `small` (idx0)
resident, so family chat stays responsive during image gen. Models to keep are set per unit by the
`FREE_GPU_KEEP` env (code default `chat,small`; the idx1 units also keep `small-uncensored`). Everything else running (`coding`, or a split `big`) is evicted
and reloads on demand. It triggers **only on generate**, not on page loads. Configurable via
`LLAMASWAP_URL` + `FREE_GPU_KEEP` env in the unit. Verified: with `coding` resident
(idx1 = 32.1 GB), a queued run auto-unloaded **only** `coding` (chat/small untouched) — log shows
`free_gpu: unloading ['coding'] before generation (keeping ['chat', 'small'])`.

**Idle watchdog (reverse direction).** ComfyUI caches its models in VRAM after a run, which
would keep the card occupied and block the LLM from reloading. The same hook runs a background
task that, after `FREE_GPU_IDLE_SECS` (default 300s) with no generation, unloads ComfyUI's models
(`comfy.model_management.unload_all_models()` + `soft_empty_cache(force=True)`) to release the
card, then warms `FREE_GPU_RESTORE` back via llama-swap: `coding` for `comfyui-open`, `chat` for
`comfyui-secure`, nothing for `comfyui-qwen` (empty). That returns the box to its daily resident
state (coding + chat + small) with no manual step. Runs at most once per idle period; set
`FREE_GPU_IDLE_SECS=0` to disable.

**Release on request (ADR-0048).** An LLM requested inside that 300 s window used to crash on load
(out of memory, HTTP 500) until the watchdog ran. llama-swap now launches every model through
`scripts/gpu-preflight.py`: if a ComfyUI process holds more than 1 GiB on the model's card, it
writes `/srv/ai/var/free-gpu/gpu<N>.request`. It also asks instances holding almost nothing if their hook has
dropped a `gpu<N>.hook.<pid>` marker, since a render may have just been submitted. The hook polls every 0.5 s:
- **Idle:** it releases its models, cancels its pending `FREE_GPU_RESTORE` warm-up and acks `released`.
  The model then loads about 1–2 s later.
- **Rendering:** it acks `busy`, and the preflight fails the load at once (exit 75, HTTP 500) instead of
  crashing the render.

No answer within 30 s means the load goes ahead anyway; that happens while a ComfyUI instance still runs
the old hook. Logs: `[gpu-preflight] …` in `journalctl -u llama-swap`, and
`free_gpu: released the card for <model> on llama-swap's request` in the ComfyUI unit's journal.

**Shared idx1 (`FREE_GPU_YIELD_TO`, audit C8).** `comfyui-qwen` (on-demand, ~29 GB per render)
shares idx1 with the always-on `comfyui-open`. Before this fix, `comfyui-open`'s watchdog could warm
`coding` (~30 GB) back mid-render and OOM the Qwen job. `comfyui-open` therefore sets
`FREE_GPU_YIELD_TO=comfyui-qwen.service`. Every 30 s check runs `systemctl is-active` on that unit.
While the unit is in any state other than `inactive`/`failed`, `comfyui-open` still releases its own
cached models when idle, but doesn't warm `coding`. If the state can't be read, the hook treats
the unit as running and doesn't warm. A unit systemd doesn't know reads as `inactive`, so at
startup the hook warns about any misspelt `FREE_GPU_YIELD_TO` unit. Once the unit stops,
`comfyui-open` warms `coding` back within one check, as soon as it has itself been idle for
`FREE_GPU_IDLE_SECS`. It does this even if `comfyui-open` rendered nothing meanwhile, because Qwen
renders evicted `coding`. Journal lines:
`idle watchdog running (... yield_to=['comfyui-qwen.service'])` at start, then
`comfyui-qwen.service is active; won't warm ['coding'] back meanwhile` and later
`comfyui-qwen.service no longer running; idle restore resumes` + `warmed coding back onto its card`.
This only coordinates the warm-up. Rendering on both idx1 instances at once can still OOM. The
status service's warm-ups don't check for `comfyui-qwen` either: at the end of the quiet-hours
window, and on every `server-status` start outside the window. Don't restart `server-status`
during a Qwen render.

**Installing missing models/nodes (ComfyUI-Manager).** ComfyUI-Manager is installed into
`comfyui/custom_nodes/comfyui-manager` (the install script clones it + installs its deps into the
venv). It adds a **Manager** button in the web UI so the family can install missing models and
custom nodes from a curated list — **downloads happen server-side** into `/srv/ai/comfyui/models/`,
not on the client. (Clicking a raw download link in the plain "missing models" dialog would save to
the *laptop* and is useless; use the Manager button instead, or `hf-dl` on the server.) Config lives
at `comfyui/user/__manager/config.ini`; `security_level = normal` (default) allows curated model
installs even over LAN but blocks arbitrary git/pip installs from a remote browser. To allow those
too on the trusted LAN, set `allow_git_url_install = True` / `allow_pip_install = True` or lower
`security_level` (e.g. `normal-`) — only do this on the private/Tailscale network.

**Burst performance / VRAM.** Measured on a V100 (idx1), 1024×1024 @ 20 steps: **SDXL ~12 s**
(~10 GB), **Flux fp8 ~54 s** (~23 GB resident). Both verified end-to-end via the `/prompt` API.
Output images land in `comfyui/output/`. Caveat: if someone starts a chat *during* an active
image gen, llama-swap may try to reload a 31 GB LLM onto the busy card and briefly fail/queue —
rare in home use, and it resolves once the (short) generation finishes.

### ComfyUI MCP server — image gen as agent tools (ADR-0012)

Open WebUI's native ComfyUI integration only holds **one** workflow globally and its image
"Model" dropdown just swaps the *checkpoint* inside that one graph — it can't pick between
different graph topologies (Z-Image Turbo vs Flux vs a LoRA style). For **multiple styles** and
**agent / long-running** use, we expose ComfyUI as MCP tools via the vendored
[joenorton/comfyui-mcp-server](https://github.com/joenorton/comfyui-mcp-server).

- **Clone (updatable):** `/srv/ai/src/comfyui-mcp-server` (gitignored). Four local commits
  (2026-07-05) on upstream `e0101b2`:
  - `4a70818` bug fix: `_load_workflows` didn't skip `.meta.json` sidecars → startup crash
    (parity with `get_workflow_catalog`). Candidate to upstream.
  - `148e3d9` generation results carry a ready-to-render `markdown` image link, and
    `view_image` returns markdown when `COMFY_MCP_RETURN_MARKDOWN` is set. mcpo turns MCP
    image content into an inert data URI that Open WebUI never renders.
  - `82bb418` + `2a15fde` tool-description wording: require the leading `!` for inline
    images; drop the placeholder-host example.

  Update with `git -C /srv/ai/src/comfyui-mcp-server pull --rebase`, which replays these four.
- **Venv:** `/srv/ai/venvs/comfyui-mcp` (`--without-pip` + get-pip; deps `requests`, `mcp[cli]`,
  `Pillow`).
- **Service:** `scripts/comfyui-mcp.service` (install via
  `sudo scripts/install-comfyui-mcp-service.sh`). CPU-only bridge, `User=brad`, streamable-http on
  **`0.0.0.0:9000`**, talks to native ComfyUI at `127.0.0.1:8188`. Enabled at boot (cheap, no GPU).
  A tracked launcher `scripts/comfyui-mcp-launch.py` imports upstream's `mcp` object and (a)
  forces the bind host to `0.0.0.0` (upstream hard-codes 127.0.0.1) and (b) allows the mcpo
  `Host: host.docker.internal:9000` header (FastMCP's DNS-rebinding guard else returns **421
  Misdirected Request**) — no upstream patch needed for these two. Auth-less like ComfyUI → LAN/Tailscale only.
- **Tool libraries = saved ComfyUI workflows, per audience (ADR-0050).** Each bridge serves the
  workflows saved in one folder of ComfyUI's Workflows tab (`comfyui/user/default/workflows/`):

  | Save as (Workflows tab) | Bridge | Open WebUI connection | Who sees it |
  |---|---|---|---|
  | `mcp/family/<name>` | `comfyui-mcp` `:9000` → open `:8188` | `comfyui` | group **Family** + admins |
  | `mcp/owner/<name>` | `comfyui-mcp-secure` `:9001` → secure `:8189` | `comfyui-secure` | admins only |

  - Open and secure share one `--user-directory`, so either UI can save into either folder. Each
    bridge converts and renders on its own instance. Any saved workflow works: sub-graphs, bypassed
    nodes, LoRA stacks. There's no render and no API export step. Because the open UI is auth-less, it
    can also *browse* `mcp/owner`, as it always could for every saved workflow.
  - The bridge's watcher (`COMFY_MCP_EXPORT_SOURCE`, every 15 s) runs
    `scripts/comfyui_workflow_export.py`. That loads each saved workflow into the ComfyUI frontend in
    headless Chromium and converts it exactly like the Queue button (`graphToPrompt`). It then turns
    the knobs it recognizes into `PARAM_*` placeholders, with the saved values as defaults, and writes
    the result to `/srv/ai/var/comfyui-mcp/{family,owner}/` (`COMFY_MCP_WORKFLOW_DIR`, generated, not
    tracked).
  - **Tool name** = file name, lowercased, with non-alphanumerics → `_` (`Qwen Edit 2509` →
    `qwen_edit_2509`). **Description:** add a Note (or Markdown Note) node titled `MCP description`
    and put the text in it.
  - **Knobs** are found by input name (`prompt`, `negative_prompt`, `seed`, `steps`, `cfg`,
    `width`/`height`, `length`, `input_image`, …) when all candidate nodes agree. Otherwise tag the
    node title: `User Prompt @prompt`, `Load Image @input_image`, `@steps`, `@seed`. Inside a
    sub-graph, tag the inner node. A tool needs at least `prompt` or `input_image`.
  - **Several Load Image nodes** (e.g. Qwen-Image-Edit's 3 reference images) are never auto-bound.
    Tag them `@input_image`, `@input_image_2` and `@input_image_3`. The first is required; 2 and 3
    are optional. If the caller omits one, the image saved in the workflow is used. If that is empty
    too, the loader node and its links are dropped, so the slot goes unused (fine for optional inputs
    like `TextEncodeQwenImageEditPlus` `image2`/`image3`).
  - **Any number of inputs (10 reference images, videos, audio): the workflow-JSON tools (ADR-0051).**
    Every exported workflow is also written as its full API graph to `<library>/graphs/<id>.json`. A
    workflow with no `prompt`/`input_image` knob gets no dedicated tool but is still exported as
    **JSON only** (status page pill). Chat then calls:
    1. `list_workflow_json()` returns ids, descriptions and file-input counts; `runnable: false` if a
       model or node pack is missing.
    2. `get_workflow_json(id)` returns the `graph` (`{node_id: {class_type, inputs, _meta.title}}`), a
       `file_inputs` list (every image/video/audio loader) and any `problems`.
    3. `run_workflow_json(workflow_id=id, edits={"514": {"image": "<url>"}, "459:500": {"prompt":
       "…"}})` sets only those values. File inputs take http(s) URLs or `data:` URIs, which are
       uploaded. Loaders left `""` are removed with anything that needs them, and unedited seeds are
       randomized. The response lists `applied` changes and every saved file in `outputs`.
    - **Family bridge = `edits` mode:** only existing, unwired values of a family workflow can change.
      No new nodes, inputs or links, no model-file changes, and fetched files must really be
      image/video/audio. **Owner bridge = `full` mode:** edits may add, link or delete (`null`) inputs
      and swap models, or pass a whole API `graph=`. It also has `list_model_files(folder)` to browse
      the model tree one level per call (`""` → folder types, `"loras"` → sub-folders + files, whose
      `path` is the exact loader value). Set per unit with `COMFY_MCP_CUSTOM_GRAPHS`
      (`COMFY_MCP_JSON_TOOLS=0` turns the tools off).
    - Missing models or node types are refused before queueing, with the installed choices. ComfyUI
      itself would run only the outputs that validate and report success with no image.
  - **Updates:** editing values and saving hot-reloads. Adding, removing or renaming a workflow, or
    changing its knobs or description, restarts that bridge by itself once its renders finish (exit
    75 → systemd restart + mcpo bounce, a few seconds). No sudo, no Open WebUI restart.
  - **Errors** (missing node pack on that instance, no output node) keep the last good version live. They show on the status page's **ComfyUI MCP tools** panel and in
    `journalctl -u comfyui-mcp` / `-u comfyui-mcp-secure`. Failed workflows are retried every 10 min,
    or on the next save.
  - **Grant family access:** in Open WebUI → Admin → Users → Groups, add the person to **Family**.
    The `comfyui` connection is granted to that group. Other tool servers stay admin-only unless
    granted too (Admin → Settings → External Tools → connection → access).
  - The legacy library `config/comfyui-mcp/workflows/` is no longer served. Git holds a frozen
    8-file snapshot and the rest is local only (owner policy, ADR-0012 2026-10-15 addendum).
- **Exposed via mcpo** (ADR-0011): `docker/mcpo/config.json` → `comfyui` entry, type
  `streamable-http`, url `http://host.docker.internal:9000/mcp`. **mcpo does not retry a backend
  that was down at its startup**, so the install script bounces mcpo after the service is up.
- **Secure twin (`comfyui-mcp-secure`, `:9001` → login-gated `:8189`; ADR-0026):** the same
  bridge and launcher, installed by the same script. It injects the ComfyUI-Login token from
  `comfyui/login/PASSWORD` and re-reads the file whenever it changes, so a password reset needs
  no bridge restart. Because it holds that credential and has **no auth of its own**, it
  is **not** LAN/Tailscale-reachable:
  - A systemd IP filter (`IPAddressAllow`/`IPAddressDeny` in the unit) admits only localhost
    (e.g. the aichat bridge) and the internal `mcp-secure` Docker network (`172.31.250.0/29`).
  - **Only mcpo** is attached to `mcp-secure`. Its `comfyui-secure` entry uses
    `http://172.31.250.1:9001/mcp`.
  - Don't attach other containers to `mcp-secure` or point new clients at `:9001` without
    deliberately updating the filter.
  - The filter also allowlists the host's own LAN IP (`/32`) so the bridge can fetch its own
    `COMFY_MCP_PUBLIC_URL` links, e.g. a previous render passed back as `input_image`.
    **If the LAN IP changes, update both.**

  Check everything with `scripts/verify-mcp-lockdown.sh` (read-only; the installer runs it).
- **Tools:** per-style (`z_image_turbo`, …), `list_workflow_json` / `get_workflow_json` /
  `run_workflow_json` (above), plus `generate_image`, `run_workflow`,
  `list_workflows`, `list_models`, async jobs (`get_job`, `get_queue_status`, `cancel_job`),
  `regenerate`, `view_image` (inline base64), `list_assets`, `get_asset_metadata`,
  `get/set_defaults`, publish tools. Long renders return `{"status":"running","prompt_id":…}` —
  poll `get_job(prompt_id=…)`. Ideal for agents/long-running processes.
- **Manual import (legacy / ad hoc):** `scripts/comfyui_workflow_import.py <name> --from-media
  <render.png>` still templatizes the API graph embedded in a render into any directory
  (`--dest-dir`). The exporter above uses the same engine. The status page's old render-based **Sync**
  panel is gone (ADR-0050).
- **Image-input (edit) tools, e.g. `qwen_image_edit_2509`:** `prompt` and `input_image` are
  required. `input_image` is an http(s) URL or a `data:` URI. The bridge downloads it and uploads it
  to that instance's input folder as `mcp_<sha256>.<ext>`. In Open WebUI the practical source is an
  image generated earlier in the chat: the model passes that render's `/view?filename=…` URL back
  in. Images you attach to a chat message aren't forwarded to MCP tools.
- **GPU coordination:** the tool hits ComfyUI's `/prompt`, so the existing `free_gpu` hook still
  fires regardless of caller: it unloads the LLM on that instance's card and the idle watchdog warms
  it back (see "Auto-free the GPU" above).
- **Displaying images inline:** mcpo serializes an MCP `ImageContent` (what `view_image`'s
  `FastMCPImage` produces) into an inert data-URI **string**; Open WebUI feeds that to the model
  as text and never renders it. So every generation tool response includes a **`markdown`** field
  (`![id](http://<server-LAN-ip>:8188/view?filename=…)`) and `view_image` returns the same — the
  model echoes it and OWUI renders the image. The URL is built from **`COMFY_MCP_PUBLIC_URL`**
  (set to the host's LAN/Tailscale address in `comfyui-mcp.service`; the bridge still *connects*
  to ComfyUI on localhost). It must match how the browser reaches the box (NOT
  `host.docker.internal`/`127.0.0.1`, which the browser can't resolve). `COMFY_MCP_RETURN_MARKDOWN=1`
  enables the markdown path. **If the server's LAN IP changes, update `COMFY_MCP_PUBLIC_URL`.**
- **Reliable inline embedding (recommended):** models sometimes present the link as a plain
  `[link](…)` (dropping the leading `!` → hyperlink, not image) or copy a **placeholder host**
  like `http://host:8188/…` (→ broken-image icon). The deterministic fix is an **OWUI Filter
  Function** — `docker/open-webui/functions/comfyui_inline_images.py` — whose `outlet` (a) rewrites
  any ComfyUI `/view?...filename=…` link or bare URL into `![](…)`, and (b) normalizes
  placeholder/loopback hosts (`host`, `localhost`, `127.0.0.1`, `host.docker.internal`) to the real
  browser-reachable address (Valve `comfyui_base_url`, default `http://<host-ip>:8188`).
  Model-independent. Install once: OWUI **Admin Panel → Functions → `+` (New Function)** → paste
  the file contents → Save → toggle it **on** (global). If your browser reaches the box via
  Tailscale, set the `comfyui_base_url` Valve accordingly.

Verified live 2026-07-05: `POST /comfyui/z_image_turbo {"prompt":…}` through mcpo (bearer
`MCPO_API_KEY`) → async job → `z-image-turbo_*.png` in `comfyui/output/`; all 18 tools listed at
`http://<host>:8000/comfyui/docs`. Register in Open WebUI the same way as other mcpo tools
(Admin Panel → Settings → Integrations → `http://mcpo:8000/comfyui`).

## aichat — terminal LLM client + comfyui image gen (ADR-0025)

A lightweight terminal client for talking to the models over SSH, with the
comfyui-secure image tools wired in. Tracked snapshot (config template, role,
mcp.json, the bridge patch, attribution) lives in `config/aichat/`; the running
client is **local & gitignored**. Upstream pieces are all **sigoden / MIT**:
[`aichat`](https://github.com/sigoden/aichat),
[`argc`](https://github.com/sigoden/argc),
[`llm-functions`](https://github.com/sigoden/llm-functions) (pinned `616d8d8`).

- **Binaries:** `~/.local/bin/{aichat,argc}` (static musl, no sudo/cargo needed).
- **Config:** `~/.config/aichat/config.yaml` (perms `600`) — points at LiteLLM
  `:4000`, lists all served models, default model `aiserver:chat-uncensored`,
  `save: false` (no transcript logging). Template: `config/aichat/config.example.yaml`
  (replace the `api_key` placeholder with `LITELLM_MASTER_KEY` from `docker/.env`).
- **Default role:** `~/.config/aichat/roles/default.md` (from
  `config/aichat/roles/default.md`), applied to every session via
  `cmd_prelude`/`repl_prelude: role:default`. Its frontmatter `use_tools: comfyui`
  is what **activates the tools**; the body routes unqualified "generate an image"
  requests to the local `comfyui_secure_krea2_turbo_bf16` workflow.
- **MCP tools:** `llm-functions` clone at `/srv/ai/tools/llm-functions` (aichat's
  `functions_dir` is a symlink to it). `mcp.json` (from
  `config/aichat/llm-functions-mcp.json`) lists the comfyui-secure MCP
  (`http://127.0.0.1:9001/mcp`). The **bridge** (`mcp/bridge/index.js`) is patched
  (`config/aichat/llm-functions-bridge.patch`, +77/−8, MIT) to:
  (a) speak streamable-http/SSE;
  (b) repair the comfyui schema's typeless numeric params so aichat doesn't loop on
  `{"width":{"width":1024}}`;
  (c) listen on loopback only (`MCP_BRIDGE_HOST`, default `127.0.0.1`; ADR-0026).

  Run `argc mcp start` once in the clone to generate `functions.json` + `bin/` shims.
- **Bridge service:** `scripts/aichat-mcp-bridge.service` keeps the bridge alive on
  `127.0.0.1:8808`, kernel-filtered to localhost (`IPAddressAllow=localhost`,
  `IPAddressDeny=any`). It has no auth and holds a live session to the login-gated `:9001`.
  Install: `sudo scripts/install-aichat-mcp-bridge.sh`. The bridge has **no
  reconnect logic**, so the unit declares `After=` + `PartOf=comfyui-mcp-secure.service`:
  a restart of the upstream MCP (`:9001`, e.g. `systemctl restart comfyui-mcp-secure`
  after a workflow-param change) now auto-restarts the bridge. It is tied to
  `comfyui-mcp-secure`, **not** `comfyui-secure` (`:8189`) — quiet hours stops/starts
  the latter and `PartOf` doesn't propagate *start*, which would strand the bridge.
- **No `[Y/n]` prompt:** `tools/llm-functions/.env` (gitignored) sets
  `LLM_MCP_SKIP_CONFIRM=comfyui_secure_[a-z0-9_]+` so the comfyui tools run without
  confirmation; other MCP servers added later still prompt.

**Two gotchas (both cause "no image generated, model prints a fake URL"):**

1. **Tools activate via the role, not a top-level `use_tools`** — aichat ignores a
   top-level `use_tools`; it only attaches tools from `--use-tools`, the REPL
   `.use-tools`, or a role/agent frontmatter. If tools aren't attached, the model
   invents a textual `<tool_call>` **and hallucinates a result URL** (we saw a bogus
   `s3.amazonaws.com` link) — nothing is generated and nothing leaves the box.
2. **Each tool-using model needs `supports_function_calling: true`** in its config
   entry.

From-scratch rebuild: install the two binaries; clone `llm-functions` at `616d8d8`
and `git apply config/aichat/llm-functions-bridge.patch`; `cd` in and
`npm --prefix mcp/bridge install`; copy `config/aichat/llm-functions-mcp.json` →
`mcp.json`; `argc mcp start`; copy the config template + role into
`~/.config/aichat/` (fill the key, `chmod 600`); symlink `functions_dir`; create
the `.env` skip-confirm line; `sudo scripts/install-aichat-mcp-bridge.sh`.

## Personal-assistant gateways — OpenClaw + Hermes (2026-07-21)

Two self-hosted **always-on assistant gateways** run as app-tier containers
(compose `/srv/ai/docker/`), both talking to the native models through the
LiteLLM gateway (`host.docker.internal:4000`). They are the front door of the
"assistant" layer; heavier work is delegated to the existing tiers (n8n
automations, Copilot CLI / coding models, ComfyUI + plan-build + llama-swap-mode
MCPs). See **ADR-0016** for the layered decision and framework comparison
(OpenClaw vs Hermes vs pi.dev).

| Service   | Image                                  | Access                | Purpose |
|-----------|----------------------------------------|-----------------------|---------|
| openclaw  | `ai-server/openclaw:2026.7.1-node24.22.3` (built from `ghcr.io/openclaw/openclaw:2026.7.1` + patched Node + skill-dep binaries, see `docker/openclaw/Dockerfile`) | `http://localhost:18789` over an SSH tunnel (`ssh -N -L 18789:127.0.0.1:18789 <user>@<host>`) — the Control UI needs a secure context (see below) | Multi-channel assistant gateway + Control UI |
| hermes    | nousresearch/hermes-agent:latest       | `http://<host>:9119` (dashboard), `:8642` (API) | Agentic assistant (self-improving skills) |

**Model wiring (both):** primary `chat` (always-warm MoE), fallback `coding`,
utility/small tasks `small` — i.e. the daily-mode trio, so no GPU swap on normal
use. All authenticate to LiteLLM with `LITELLM_MASTER_KEY`.

**One-time setup (host, non-privileged):**
```bash
cd /srv/ai/docker
cp .env.example .env   # if not already; fill in the assistant secrets (below)
../scripts/assistants-seed.sh          # seeds gitignored /srv/ai/{openclaw,hermes}
docker compose up -d openclaw hermes
```
`assistants-seed.sh` is idempotent: it creates the runtime dirs (uid/gid 1000,
matching `brad`) and seeds each config **only if missing** (so agent-written
state, schema migrations, and learning-loop skills survive). It copies the
tracked templates `docker/openclaw/openclaw.json` + `docker/hermes/config.yaml`
and injects the LiteLLM key into Hermes' live config.

**OpenClaw** (`ghcr.io/openclaw/openclaw`, Node daemon, runs as `node`/uid 1000):
- Config = JSON5 at `/srv/ai/openclaw/state/openclaw.json` (writable; OpenClaw runs
  schema migrations). A dedicated `litellm` provider (`api: openai-completions`,
  `baseUrl: http://host.docker.internal:4000/v1`, `apiKey: "${LITELLM_API_KEY}"`)
  lists `chat`/`coding`/`small`;
  `agents.defaults.model.primary = litellm/chat`, `fallbacks = [litellm/coding]`.
- Each model's `contextWindow` is the server's per-request `--ctx-size` in daily mode
  (`chat` 196608, `coding` 163840, `small` 131072), never more — a larger claim makes
  OpenClaw send prompts llama.cpp rejects instead of compacting first. Seeding never
  overwrites the live config, so after a ctx change also edit
  `openclaw/state/openclaw.json` (+ `.last-good`) and
  `openclaw/state/agents/main/agent/plugins/litellm/catalog.json` with the container
  stopped.
- **Must** set `gateway.mode: "local"`, `gateway.bind: "lan"` and an
  `OPENCLAW_GATEWAY_TOKEN` (env SecretRef) — a loopback bind makes the published
  port unreachable; a LAN bind without a token is refused.
- The canonical config was generated with
  `openclaw onboard --non-interactive --accept-risk --auth-choice custom-api-key
  --custom-provider-id litellm --custom-base-url http://host.docker.internal:4000/v1
  --gateway-bind lan --gateway-token-ref-env OPENCLAW_GATEWAY_TOKEN` then patched
  with the 3-model roster. `OPENCLAW_SKIP_ONBOARDING=1` keeps the container
  declarative. Diagnose config issues with `docker compose exec openclaw node
  openclaw.mjs doctor`. Three persistent dirs: `state`, `workspace`, `auth-secrets`.
- Verified live 2026-07-21: `openclaw agent --agent main -m "…"` →
  `winnerProvider: litellm, winnerModel: chat, result: success`.
- **Control UI needs a secure browser context** (WebCrypto device identity): plain
  `http://<host>:18789` loads, but its login is refused (`1008 control ui requires
  device identity`). `gateway.controlUi.allowInsecureAuth` (set in our config, and
  flagged by OpenClaw's security warning at startup) doesn't help: it only applies to a
  loopback peer, and behind Docker's port mapping every browser arrives from the bridge
  IP. **Use an SSH tunnel** (chosen 2026-07-21, kept 2026-10-15 — ADR-0016 addendum):
  - On your computer: `ssh -N -L 18789:127.0.0.1:18789 <user>@<host>`, then open
    `http://localhost:18789` (the status page links there, marked "SSH tunnel"). Paste
    `OPENCLAW_GATEWAY_TOKEN` (`docker/.env`) on first login. `localhost` is a secure
    context, and OpenClaw treats a token-authenticated `localhost` browser arriving via
    the docker bridge as container-local, so it pairs the browser automatically.
  - Always-on (Mac): a LaunchAgent (`~/Library/LaunchAgents/com.openclaw.tunnel.plist`,
    `RunAtLoad` + `KeepAlive`, recipe from 2026-07-21) can run `ssh -N` against a
    key-auth `~/.ssh/config` host carrying `LocalForward 18789 127.0.0.1:18789`; check
    it with `launchctl list | grep openclaw`. Simpler: add that `LocalForward` line to
    the host you normally SSH in with, so the tunnel is open whenever a session is
    (extra sessions just warn that the port is already in use).
  - Not used: Tailscale Serve HTTPS (works, but enabling tailnet HTTPS certificates
    permanently publishes the machine's tailnet name in public Certificate Transparency
    logs) and `dangerouslyDisableDeviceAuth` (drops the device check for every client).
- **Update deliberately by rebuilding the local image**, never with the in-app
  self-updater (ephemeral container layer). The image is built locally
  (`ai-server/openclaw:<tag>`, see the image-extension bullet below), so
  `docker compose pull` doesn't update it. Bump the tag, then
  `docker compose build openclaw && docker compose up -d openclaw`. The auto-updater is
  off by default. The "Update available" startup banner checks the **npm** registry
  (`2026.7.1-2`), whose `-N` patch suffix is **not** published as a GHCR image tag,
  so it's a cross-channel false positive for the container — silenced with
  `update.checkOnStart: false`. GHCR ships the base `2026.7.1` release image.
- **Skills are allowlisted** to cut error-state noise. The image bundles ~53 skills;
  most sit in "needs setup" because they need macOS APIs (apple-notes, things-mac,
  peekaboo, sonos…) or personal cloud-account CLIs (1password, trello, xurl…) that
  can't work on this headless Linux box. `skills.allowBundled` is an **allowlist**
  (managed/workspace skills unaffected) pinned to the 19 that work here — the 15
  dependency-free ready ones plus `video-frames`, `session-logs`, `github`,
  `gh-issues`. `allowBundled` blocks the rest from the agent but does **not** flip
  the Control-UI enabled toggle, so the 34 unwanted skills are *also* set
  `skills.entries.<key>.enabled: false` (what the UI reads → they show disabled).
  Result: **skills Errors: 0**.
- **A few skill deps are baked into a local image extension** rather than installed
  at runtime (the in-app "install dependency" button targets `/usr/local` in the
  ephemeral layer and even suggests `brew`, so it won't persist and the container is
  non-root). `docker/openclaw/Dockerfile` extends the pinned upstream image with
  `ffmpeg` (video-frames), `jq` + `ripgrep` (session-logs needs both) and `gh`
  (github/gh-issues); compose builds it as `ai-server/openclaw:<tag>`. **User-installed
  skill *content*** (ClawHub/git) already persists under the mounted `state` dir
  (`~/.openclaw/plugin-skills`, `skill-workshop`) — no extra volume needed; only
  dependency *binaries* need the image extension. When updating, bump the tag in all three
  places together: compose `build.args.BASE_IMAGE` (this is the value used, since a build arg
  overrides the Dockerfile's default), compose `image:`, and the Dockerfile's
  `ARG BASE_IMAGE`. Then `docker compose build openclaw`.
- **Node is overridden in the image** (2026-11-23): OpenClaw 2026.7.1 ships Node 24.16.0, hit by
  the Brotli decompression bug CVE-2026-111497 (fixed in 24.22.1), and OpenClaw is the only container
  that actually runs Node. Rather than a four-month OpenClaw jump, the Dockerfile copies
  `/usr/local/bin/node` from `node:<NODE_IMAGE>` (same major 24, module ABI 137, so native modules
  still load). For a Node fix, bump `NODE_IMAGE` (compose `build.args`, the Dockerfile default and
  the `-node<ver>` suffix on compose `image:`), then build and `docker compose up -d openclaw`.
  When bumping `BASE_IMAGE`, drop the override if upstream's Node is already newer
  (`docker run --rm --entrypoint node <image> -v`).

**Hermes** (`nousresearch/hermes-agent`, Nous Research; s6-overlay PID 1):
- **TUI-first** but runs headless here via `command: ["gateway", "run"]`; the web
  dashboard (`:9119`, basic-auth) and OpenAI-compatible API server (`:8642`,
  key-gated) are enabled by env. Single state volume `/srv/ai/hermes` → `/opt/data`
  (config, `.env`, sessions + FTS5 DB, memory, **agent-written skills**).
- Config = `/opt/data/config.yaml`: `model.provider: custom`,
  `base_url: http://host.docker.internal:4000/v1`, `default: chat`, `api_key` =
  the LiteLLM master key (injected by the seed script; the tracked template holds
  a placeholder). `OPENAI_BASE_URL` is **not** honored for the `custom` provider.
- Do **not** pass `user:` — Hermes remaps its internal user via
  `HERMES_UID`/`HERMES_GID` (both `1000`); `--user` breaks the s6 tree.
- The self-improving skill loop **executes code inside the container** (isolation
  is why we containerize). The `:8642` API + `terminal.backend: local` means keyed
  callers run agent work as the container user — keep it LAN/firewalled.
- Verified live 2026-07-21: `POST :8642/v1/chat/completions {model:"hermes-agent"}`
  → `"pong"` (drove `chat` via LiteLLM).

**Secrets** (in `docker/.env`, gitignored; template `.env.example`):
`OPENCLAW_GATEWAY_TOKEN`, `HERMES_DASHBOARD_USER`/`HERMES_DASHBOARD_PASSWORD`,
`HERMES_API_SERVER_KEY` (generate the tokens with `openssl rand -hex 32`). Both
reuse `LITELLM_MASTER_KEY` for the model backend.

## Network exposure & firewall (2026-07-07)

The AI services bind `0.0.0.0` and are meant for the **trusted LAN + Tailscale
only** — they must never be port-forwarded to the public internet. Auth posture:

| Service | Port | Auth |
| --- | --- | --- |
| ComfyUI **open** (`comfyui-open`) | 8188 | **none** — do NOT expose to WAN |
| ComfyUI **locked** (`comfyui-secure`) | 8189 | ComfyUI-Login (basic password only) |
| Open WebUI | 3000 | app login |
| Filebrowser (ComfyUI media) | 8083 | own login (change admin/admin on first visit) |
| LiteLLM gateway | 4000 | `LITELLM_MASTER_KEY` |
| mcpo | 8000 | `MCPO_API_KEY` |
| OpenClaw gateway | 18789 | `OPENCLAW_GATEWAY_TOKEN` (+ bridge 18790) |
| Hermes dashboard | 9119 | basic auth (`HERMES_DASHBOARD_*`) |
| Hermes API server | 8642 | `HERMES_API_SERVER_KEY` |
| SearXNG | 8888 | none |
| llama-swap mgmt | 127.0.0.1:9090 | localhost-only (safe) |
| ComfyUI MCP bridge **open** (`comfyui-mcp`) | 9000 | none — same exposure as `:8188` |
| ComfyUI MCP bridge **secure** (`comfyui-mcp-secure`) | 9001 | none on the bridge (it injects the `:8189` login) → **kernel-filtered to localhost + mcpo** via the internal `mcp-secure` network (ADR-0026) |
| aichat MCP bridge | 127.0.0.1:8808 | none → loopback bind + kernel filter (ADR-0026) |
| Status dashboard (`server-status`) | 9095 | sign-in (one shared password) + same-origin/CSRF checks on every action; read-only JSON open to the host + containers only (ADR-0027) |

Services that hold credentials for *another* service (the two secure-canvas MCP bridges) are
fenced with per-unit systemd IP filters (`IPAddressAllow`/`IPAddressDeny`). These hold
regardless of ufw's state. Verify: `scripts/verify-mcp-lockdown.sh`.

The box sits behind home-router NAT (`eno1 = <host-ip>/22`), so nothing is
WAN-reachable unless the router forwards a port. **ufw is the second layer
([ADR-0028](adr/0028-host-firewall-ufw.md)).** It is installed and maintained by a script
with a dead-man switch. Agents can't sudo, so the owner runs it:

```bash
scripts/setup-firewall.sh --dry-run        # show the plan (no root needed)
sudo /srv/ai/scripts/setup-firewall.sh     # pre-flight → plan → apply → verify → type "keep"
scripts/verify-firewall.sh                 # check any time (sudo adds the rule-level checks)
```

What it enforces:

| Source | Allowed |
| --- | --- |
| Docker containers (`172.16.0.0/12`) → host | **only** TCP `4000` LiteLLM, `8188` ComfyUI open, `9000`/`9001` MCP bridges, `9095` status JSON, `9120` mode MCP, `9130` browser-fetch MCP. Everything else is **rejected** ("connection refused" right away), including SSH, Samba, `:9100`, `:8675`, `:8189`, `:8190`. |
| LAN (`192.168.4.0/22`, the ULA `/64`, link-local) | everything |
| Tailnet (`tailscale0`, plus `41641/udp` for direct connections) | everything |
| Anywhere else | SSH `22/tcp` only (anti-lockout) |
| Docker-**published** ports (`:3000`, `:8000`, `:8083`, …) | LAN + tailnet only. These bypass ufw's INPUT rules, so a managed `DOCKER-USER` block in `/etc/ufw/after.rules` drops non-LAN sources arriving on `eno1`. It also **rejects containers** that dial a published port via the host's address from another Docker network (that path is forwarded, so the container rule above never sees it). |

**How the installer stays safe:**
- It refuses to start unless its pre-flight checks pass, including
  `verify-firewall.sh --preflight`, and while an earlier run is still unconfirmed or
  a rollback is running.
- It snapshots `/etc/ufw`, `/etc/default/ufw`, the chain policies and the
  `DOCKER-USER` rules, and arms a **300 s auto-rollback** (a transient systemd
  timer, retried every 30 s if a rollback attempt fails) before changing anything.
  If any of that changed while the `y`/`N` prompt was waiting, it stops instead,
  with nothing changed.
- After applying, it runs the full verifier as root. **Any FAIL, or an
  inconclusive result (exit 3), rolls back automatically** without asking.
- Then, from your Mac, **open a NEW SSH session** and load Open WebUI and the
  dashboard. Type `keep` only if both work.
- Any other answer, no answer, Ctrl-C, a dropped session or an error rolls back.
- **Reboot or power loss before `keep`:** a `ufw.service` drop-in
  (`/etc/systemd/system/ufw.service.d/ai-fw-rollback.conf`, installed by the
  installer) restores the snapshot's files at boot, before ufw loads them. It does
  nothing unless a run is unconfirmed (`/etc/ufw/ai-fw-snapshot/PENDING`). If that
  restore fails, ufw doesn't load at all, so the box boots open and stays
  reachable over SSH. `systemctl status ufw` shows the failure.
- Every rollback checks the live result: the files, whether ufw is loaded (or fully
  unloaded) as before, the chain policies and `DOCKER-USER`. A firewall table it
  can't read counts as a failure. If anything fails it says `ROLLBACK FAILED`, keeps
  the snapshot and the `PENDING` marker (so the timer and the next boot retry), and
  prints the retry command.
- Re-running is safe (idempotent). Rules you added by hand without an `ai-fw:`
  comment are never touched.

**Adding a container→host dependency:**
1. Add the port to `DOCKER_HOST_PORTS` in **both** `scripts/setup-firewall.sh` and
   `scripts/verify-firewall.sh` (at most 15 ports).
2. Re-run the installer.

Containers must reach **other containers by Docker DNS name**, e.g. Open WebUI
tool servers at `http://mcpo:8000/<name>`. Never use the host's IP, `aipcub.local` or
the Tailscale IP plus a published port: that path goes back through the host and is
rejected, from the same Docker network and from any other. The verifier flags any
Open WebUI admin tool server set up that way.

**Undoing it:**
- During setup, rollback is automatic.
- Later, `sudo /bin/sh /etc/ufw/ai-fw-snapshot/rollback.sh` restores the state from
  before the **last** run.
- In an emergency, run `sudo ufw disable && sudo iptables -F DOCKER-USER`.
- The boot safety net is inert once a run is kept. To remove it anyway:
  `sudo rm /etc/systemd/system/ufw.service.d/ai-fw-rollback.conf && sudo systemctl daemon-reload`.
  The next installer run puts it back.

**Verifier exit codes:** `0` pass, `1` FAIL, `3` inconclusive (run without sudo, so
the rule-level checks were skipped).

ufw logs blocked packets to the kernel log: `[UFW BLOCK]`, `[AI-FW DOCKER BLOCK]`
for the non-LAN published-port drop, and `[AI-FW DOCKER XNET]` for containers
reaching a published port through the host.

Never port-forward `:8188` (or anything else). If you must reach a service from
outside, use Tailscale. To reset the locked instance's password:
`sudo /srv/ai/scripts/reset-comfyui-password.sh` (see ADR-0013), then set the new
one at `:8189/login`. The secure MCP bridge picks it up by itself.

## Mounting /srv/ai over SMB (macOS / Windows) — 2026-09-13

For bulk file management and cleanup, mount `/srv/ai` natively in macOS Finder or
Windows Explorer via **Samba (SMB3)**. Config is repo-tracked and installed by a
sudo script; rationale is in [ADR-0022](adr/0022-samba-share-srv-ai.md).

- Canonical config: [`config/smb.conf`](../config/smb.conf) (SMB3-only,
  `smb encrypt = required`, port 445 only; listens on all addresses but
  `hosts allow` admits only loopback, the LAN, the tailnet and IPv6
  ULA/link-local, **never** the docker networks or the public internet; single
  share `srv-ai` → `/srv/ai`, macOS `vfs_fruit` interop).
- Installer: [`scripts/setup-samba.sh`](../scripts/setup-samba.sh) — idempotent;
  agents cannot sudo, so run it yourself:

```bash
sudo /srv/ai/scripts/setup-samba.sh
```

It installs Samba, deploys the config (backs up any existing `/etc/samba/smb.conf`,
validates with `testparm`), prompts once for an SMB password for `brad`
(separate from the login password), then enables `smbd`, disables the unused
`nmbd`/NetBIOS daemon and checks that smbd listens on `0.0.0.0:445 [::]:445`.
It makes no firewall changes: `scripts/setup-firewall.sh` (ADR-0028) already
allows the LAN and the tailnet on every port. (Older versions of this script added
ufw rules for 445 on `tailscale0` and the LAN subnet; they are redundant and
harmless.)

Mount from any device on the tailnet or LAN (use the server's Tailscale IP or its
LAN IP; find them with `tailscale ip -4` and `ip -4 addr show eno1`):

```
macOS    Finder → Go → Connect to Server →  smb://<server-ip>/srv-ai
Windows  Explorer address bar →             \\<server-ip>\srv-ai
```

Log in as **`brad`** with the SMB password set above.

**Caveats.**
- **Not internet-facing**: SMB admits only loopback, LAN, tailnet and IPv6
  ULA/link-local sources (`hosts allow`), behind ufw.
  Encryption is required; if a legacy client can't mount, relax `smb encrypt` to
  `desired` in `config/smb.conf` and re-run the installer.
- **Root-owned files** under `/srv/ai` (some model/LoRA files created via sudo)
  can't be modified/deleted over SMB as `brad`. Fix per-directory as needed, e.g.
  `sudo chown -R brad:brad /srv/ai/comfyui/models/loras` (the installer prints the
  count of non-`brad`-owned paths).
- **Tightening to tailnet-only:** in `config/smb.conf`, reduce `hosts allow` to
  `127.0.0.1 ::1 100.64.0.0/10 fd7a:115c:a1e0::/48`. The firewall trusts the whole
  LAN (ADR-0028), so `hosts allow` is what restricts SMB.
- **Don't go back to `bind interfaces only = yes`**: Samba silently skips
  `tailscale0` (point-to-point, no broadcast flag) and binds the LAN's rotating
  IPv6 privacy addresses only at startup (ADR-0022, 2026-10-15 addendum).
- **Changed LAN subnet?** Update the `192.168.4.0/22` entry in `hosts allow`.
- **Credential stores are hidden** (`veto files`, ADR-0022 2026-10-16 addendum):
  `docker/.env`, `scripts/server-status.env`, the dashboard's `auth.json`,
  ComfyUI-Login's `PASSWORD`/`.secret-key.txt`, ai-toolkit's `aitk_db.db*`,
  OpenClaw's `auth-secrets/`/`state/`/`openclaw.bak-*`, `hermes/`, every `backups`
  folder, ComfyUI-Manager's `comfyui_*.log` and the encrypted `storage/` volume
  (with ComfyUI's `*-secure` links) are invisible and can't be opened or created
  over SMB. The match is by name at any depth, so same-named items are hidden too
  (e.g. `docker/hermes/`, `comfyui/backups/`). Use SSH for all of these.
- **Keep it that way:** put backups in a folder named `backups` (mode 0700, e.g.
  `storage-bulk/backups/`), and never link or hardlink a hidden item under another
  name (Samba checks names, not targets). For a new secret file, add its name to
  `veto files` and to `STORES` in `scripts/verify-smb-veto.py`, then re-run the
  installer. Check with `scripts/verify-smb-veto.py` (read-only, no sudo; add
  `--repo-only` before deploying a change).

### Managing SMB accounts & passwords

The SMB password is stored **separately from the Linux login password**. With the
default `tdbsam` backend (used by our config) accounts live in
`/var/lib/samba/private/passdb.tdb` (root-only, mode 0600) as an **NT hash** (MD4
of the UTF-16 password — not plaintext, but unsalted, so keep that file root-only
and use a strong password). Changing the Linux/SSH password does **not** change the
SMB password, and vice-versa.

```bash
# Change brad's SMB password (prompts twice, no echo):
sudo smbpasswd brad

# Add an SMB account (must already be a unix user):
sudo smbpasswd -a <user>

# List SMB accounts:
sudo pdbedit -L            # add -v for full detail

# Disable / re-enable an account without deleting it:
sudo smbpasswd -d <user>
sudo smbpasswd -e <user>

# Remove an SMB account entirely:
sudo smbpasswd -x <user>
```

No `smbd` restart is needed — changes take effect on the next login (existing
mounted sessions persist until they reconnect). To grant another person access,
first create the unix user (`sudo adduser <user>`), add them to `valid users` in
`config/smb.conf` (re-run `setup-samba.sh` to redeploy), then `sudo smbpasswd -a
<user>`. The installer itself runs `smbpasswd -a brad` only on first run (it checks
`pdbedit -L`), so routine rotation is just `sudo smbpasswd brad`.

Who's currently connected / open files:

```bash
sudo smbstatus              # sessions, shares, and locked files
```



## Backups (audit E7)

No automated backup exists for anything on this box; everything below is manual.

**Decision (owner, 2026-10-17).** Full-disk/partition images, taken from Windows
(dual-boot or an external imaging tool) and written to the owner's NAS. This
covers the whole-disk contents at the block level — root filesystem, Docker
volumes (`open-webui-data`, `filebrowser-data`, etc.), `openclaw/` and `hermes/`
state, and the encrypted storage partition — without needing per-service backup
scripts.

- **Encrypted storage partition:** imaged **locked** (raw LUKS2 ciphertext), so
  the NAS copy needs no extra protection on its own — it's useless without the
  passphrase. Image it with the volume closed (`sudo
  /srv/ai/scripts/storage-crypt.sh lock` first) so the capture isn't mid-write.
  Keep the passphrase itself somewhere durable and separate from the NAS (a
  password manager, not a file next to the backup) — see the 2026-10-17 LUKS
  reformat: a forgotten passphrase with no recovery material meant the volume
  had to be wiped and recreated from scratch.
- **LUKS header (2026-11-06 incident):** booting Windows with the ADATA disk attached
  let it "initialize" the disk (GPT + 16 MB MSR), zeroing both 4 KiB LUKS2 binary headers.
  The JSON metadata and keyslots (16 MiB onwards) survived, so the header was rebuilt
  from the secondary JSON (copy first 32 MiB, rebuild the two binary headers with a new
  salt/checksum, test with `cryptsetup open --test-passphrase`, then write 20 KiB and zero
  the backup GPT in the last 33 sectors; `e2fsck` clean). Keep `sudo
  scripts/storage-crypt.sh backup-header` output (`~/backups/aidata-luks-header-*.img`,
  mode 600, copy it off the machine) and **disconnect the encrypted disk (or never boot
  Windows) when Windows is booted**; never answer "initialize" for it.
- **Running services:** Docker containers and the two ComfyUI instances write
  to disk continuously. An image taken while they're running captures a
  crash-consistent (not necessarily application-consistent) state — fine for
  disaster recovery, but don't expect a perfectly clean restore of an
  in-flight database write. Stopping `docker compose` and the ComfyUI services
  before imaging avoids this if a cleaner snapshot is wanted.
- **Not covered by this repo:** restore procedure, image rotation/retention,
  and verifying a restored image boots are entirely on the Windows/NAS side —
  out of scope for `/srv/ai`'s tracked scripts and docs.

**Future work:** revisit with a native Linux backup (e.g. `restic`/`borg` to
the NAS over SMB/SSH, or filesystem snapshots) so backups are selective,
incremental, scriptable, and restorable without booting into Windows. Whole-disk
imaging from Windows is a reasonable stopgap but is manual, all-or-nothing, and
decoupled from this repo's tooling.

### Boot-disk clone on the WD Green 2TB (ADR-0038)

A bootable copy of the Intel boot NVMe (all partitions, incl. Windows) lives on
the WD Green SN350 2TB, so a dead Intel SSD means "pick the WD in the boot menu".

- **First time (destructive, wipes the WD, ~1-3 h):** `sudo /srv/ai/scripts/backup-clone.sh clone`
  (type `ERASE`). Then `sudo /srv/ai/scripts/install-backup-clone.sh` for the weekly timer
  (Sun 04:00 America/New_York, `backup-clone.timer`).
- **Refresh by hand:** `sudo scripts/backup-clone.sh sync` (add `-n` for a dry run);
  `scripts/backup-clone.sh status` shows the last sync.
- **Failover:** reboot, open the firmware boot menu, choose the WD Green. Linux boots from
  the clone (own UUIDs in its fstab/grub). Windows may need a one-time `bcdboot` repair
  because partition GUIDs differ.
- **Not covered:** `/srv/ai/storage` (LUKS) and `storage-bulk` (HDD) are separate disks;
  see "Backups" above. The sync is a live-root rsync (crash-consistent), not a snapshot.
- **Wear:** the WD is DRAM-less QLC; weekly incrementals are light, the first copy is slow.

## Strata engine (Qwen3.8-Flash-Next) — evaluation notes (ADR-0032)

Not in production. Everything lives under gitignored paths: `src/strata` (source), `build-v100/strata`
(sm_70 build), `venvs/strata`, `models/qwen3.8-flash-next/{unsloth,strata}` (GGUF, packs, configs).
Tracked copies of the configs, results and harness are in `docs/data/flash-next/` and `scripts/flash-eval/`.

- **Run it by hand (inside an eval window, the V100s must be idle):** `scripts/flash-eval/strata-serve.sh <config.json>` serves on
  127.0.0.1:8080; stop it with **SIGTERM** (SIGINT is ignored). Load takes 2-3 minutes. Config keys: `gpu: [1, 2]` (sets
  `CUDA_DEVICE_ORDER=PCI_BUS_ID`), `layer_split: "24"`, `env`, `reasoning_effort`.
- **Behind llama-swap:** `docs/data/flash-next/window4/ls.yaml` is a working private entry (`exec` the server via
  `scripts/flash-eval/strata-serve-port.sh <cfg> ${PORT}`, `checkEndpoint: /health`, `healthCheckTimeout: 600`). Unload with
  **`GET /unload`** (a POST is a 405). Strata needs both V100s to itself, so unload the daily trio first.
- **Memory:** default arena mode pins about 80 GiB of RAM for Q4_K_XL; Q8_0 needs `--resident-budget-gib 80`. Past 256K ctx each
  V100 has only about 450 MiB of VRAM free and Strata logs a "VRAM LOW" warning.
- **Eval harness:** `scripts/flash-eval/flash-bench.py` (speed, long-prompt, needle; `BENCH_MODEL=<name>` when going through
  llama-swap), `parity.py` / `parity-cmp.py` (greedy parity), `strata-soak.py`, `toolcall-strata.py`. They have hard-coded
  `/srv/ai/var/flash-eval` paths (the frozen needle corpus is `var/flash-eval/corpus-frozen-20261023.txt`, not tracked).
- **Copilot CLI agent eval against it:** `scripts/eval-run-copilot.py --model flash --base-url http://127.0.0.1:9091/v1 ...`.

### Strata vision encoder (added 2026-10-24)

Build the CPU encoder from the llama.cpp commit pinned in Strata's `setup.py` (`LLAMA_CPP_COMMIT`):
`cmake -G Ninja -DSTRATA_VISION_CUDA=OFF -DSTRATA_PORTABLE=OFF` in `src/strata-vision` (gitignored), producing
`build/bin/strata-vision`. Add to the Strata config a `vision` block (`exe`, `mmproj` = `unsloth/mmproj-BF16.gguf`,
`model` = Q4 shard 1, `threads` 8, `max_tokens` 1024) and pass `--vision`. The CPU encoder is the default; a GPU encoder
(`-DSTRATA_VISION_CUDA=ON`, `"gpu": true`, `--vram-reserve-mib 700`, `strata-w7.json`) also fits at 512K (tested) by shrinking the expert cache. Reference: `models/qwen3.8-flash-next/strata/strata-w6.json`.

### Production `flash` model (ADR-0033, 2026-10-25)
`flash` is a llama-swap model (Strata, `config/strata/flash.json`) behind LiteLLM `:4000`. Matrix set `fn` makes it exclusive with
`coding`/`chat`/`big`/gemmas on idx1+idx2 (`small` on idx0 coexists). Select it by requesting `flash` or
`scripts/llama-swap-mode.py set flash`; `set daily` returns the trio. Cold load about 90 s. Log: `var/strata/flash.log`.

## Self-hosted GitHub Actions runner (ADR-0039)
An ephemeral, containerised runner for `bradrlaw/binit` (private repo). It runs only the
E2E smoke and a11y workflows; CI and Deploy stay on GitHub-hosted runners.

**One-time setup (you):**
1. Create a fine-grained PAT at github.com → Settings → Developer settings: resource owner
   `bradrlaw`, **only** repo `binit`, permission *Administration: Read and write*, short expiry.
2. `echo 'GH_RUNNER_PAT=<token>' >> /srv/ai/docker/.env` (file is gitignored; never paste the token in chat).
3. Start it: `cd /srv/ai/docker && docker compose --profile runner up -d --build gh-runner` (2 replicas)
   (a plain `docker compose up -d` does not start it).

**Operate:**
- Status: `gh api repos/bradrlaw/binit/actions/runners --jq '.runners[] | [.name,.status,.labels[].name] | @tsv'`
  (an idle runner is `online`; it re-registers after each job).
- Logs: `docker compose logs -f gh-runner`. Stop: `docker compose --profile runner stop gh-runner`.
- Remove: `docker compose --profile runner rm -sf gh-runner`; stale entries vanish after GitHub's
  idle timeout, or delete them in repo Settings → Actions → Runners.
- Rotate PAT: edit `.env`, then `up -d --force-recreate gh-runner`.
- Limits (compose, per replica; 2 replicas): 3 CPUs, 6 GiB, 1024 pids. `flash` pins about 72 GiB RAM, so keep them.

**In the `binit` repo (not here):** set `runs-on: binit-runner` in `e2e.yml` and `a11y.yml` only.
The job runs in the container, so the Playwright browsers install per job
(`npx playwright install chromium`; OS deps are in the image). Use Azure OIDC in the hosted
Deploy job. Never attach this runner to a public repo, and keep fork-PR workflows off.
If the iMac also hosts a runner, give it a different label. A job queued with no online
runner waits and then fails. Check current GitHub billing for self-hosted minutes.

**Firewall:** egress only; `DOCKER_HOST_PORTS` is unchanged (`scripts/verify-firewall.sh`).

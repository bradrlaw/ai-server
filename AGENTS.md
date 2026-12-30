# AGENTS.md — orientation for AI coding agents

Personal **headless AI server** (`/srv/ai`) serving local LLMs, speech-to-text,
embeddings/RAG, image/video generation, and long-running agents behind one
OpenAI-compatible API, for the owner (@bradrlaw) and family.

Read this first, then the detailed docs:
- **[README.md](README.md)** — human-facing overview.
- **[docs/architecture.md](docs/architecture.md)** — serving topology, GPU tiering, phased rollout (§6).
- **[docs/server-setup.md](docs/server-setup.md)** — the runbook: build, benchmarks, fan/power, services, ComfyUI.
- **[docs/adr/](docs/adr/)** — Architecture Decision Records. **Record notable decisions here as new ADRs.**

## Repo scope & conventions
- **This repo tracks docs + scripts + config only.** `.gitignore` is a **whitelist**:
  only `docs/`, `scripts/`, `docker/`, `config/`, `evals/`, `README.md`, `AGENTS.md`, `LICENSE`
  (and `.gitignore`) are tracked.
  Everything else under `/srv/ai` (`models/`, `venvs/`, `src/`, `comfyui/`, `datasets/`) is **local & gitignored** — do not try to commit it.
  - **ComfyUI MCP workflows stay local** (owner policy, ADR-0012 addendum): never stage files in
    `config/comfyui-mcp/workflows/` (the 8 tracked ones are a frozen snapshot, no longer served;
    local edits stay uncommitted) and add no new `!` lines for them in `.gitignore`. Since ADR-0050
    the bridges serve workflows saved in ComfyUI under `mcp/family` (open bridge, OWUI group
    "Family") and `mcp/owner` (secure bridge, admin-only), auto-exported to `var/comfyui-mcp/`.
    Any of them also runs via `get_workflow_json` / `run_workflow_json` (graph edits; ADR-0051).
- **Keep all work under `/srv/ai`.** Record design decisions as ADRs in `docs/adr/`.
- **Commits:** append the trailer `Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>`.
- Remote: `github.com/bradrlaw/ai-server` (**public** — keep secrets, tailnet IPs and other host identifiers out of tracked files).
- **Private names never reach GitHub (ADR-0055).** No personal LoRA, trigger, dataset or job names
  (or LoRA file names) in tracked files, paths, commit messages, or PR/issue text; write
  "identity LoRA" etc. Git hooks (`scripts/install-git-hooks.sh`) run `scripts/check-private-terms.py`
  on commit and push; **never use `--no-verify`**. Pipe PR/issue bodies through
  `scripts/check-private-terms.py --text` before `gh pr create/edit/comment`. The term list lives only
  in untracked `.git/info/private-terms` (+ auto-derived ai-toolkit/LoRA names); never copy terms into the repo.

## Critical operational facts (avoid these traps)
- **GPU leases (ADR-0052).** ai-toolkit training leases a V100 (the UI job's GPU 1/2, else the status-page card) via
  `scripts/gpu_lease.py`; while `var/gpu-lease/gpu<N>.json` is live, llama-swap preflight (exit 75) and
  ComfyUI (503) refuse that card and its LLM is offline. Check `python3 scripts/gpu_lease.py status`
  before GPU work. Agents train through the `ai-toolkit` MCP (`:9002`, mcpo-only).
- **Agents cannot `sudo`.** Anything privileged (systemd install/restart, apt) must be
  handed to the user as a script/command they run. Non-privileged docker + llama-swap ops are fine.
- **GPU ordering gotcha:** CUDA/llama.cpp/PyTorch order GPUs by *speed* by default
  (V100s first, Titan X last) — the OPPOSITE of `nvidia-smi`. **Always export
  `CUDA_DEVICE_ORDER=PCI_BUS_ID`** for pinning/benchmarks. llama-swap model blocks already set it.
- **Hardware:** i7-6950X, 128 GB RAM, 2 TB NVMe. GPUs: 2× Tesla V100-PCIE-32GB (sm_70, idx1/idx2)
  + 1× GTX Titan X (12 GB, Maxwell sm_52, idx0), **no NVLink** (PCIe PHB). Ubuntu 24.04, driver 580, CUDA 12.x.
  - **idx0 is a stopgap:** the original Tesla P100-16GB (sm_60) died 2026-07-27 with an uncorrectable
    HBM/ECC failure and was replaced by a spare 12 GB GTX Titan X (Maxwell sm_52). The Titan X can't run
    sm_70 kernels. MTP crashed on it with Gemma but works with Qwen4: `small-uncensored` uses it since
    2026-12-27 with a small draft batch, so the trailer's voice step still fits (ADR-0059); `small` doesn't.
    `small` (since 2026-12-14, ADR-0046) and `small-uncensored` (since 2026-12-26, ADR-0059) are
    Qwen4-35B-A3B with their routed experts in host RAM (`--cpu-moe`). With a 16 GB+ card at idx0,
    move expert layers back onto the GPU.
- **No automatic updates (ADR-0040).** unattended-upgrades is off and the NVIDIA `*580-server*` stack
  is `apt-mark hold`ed (an unattended driver bump on 2026-07-25 broke NVML until a reboot). Never
  unhold it or re-enable auto-updates. OS/kernel updates are manual: follow "OS updates and kernel
  upgrades" in `docs/server-setup.md`, gated by the read-only `scripts/os-update-check.sh pre|ready|post`.
- **CUDA 12.x only** — 13.x dropped Maxwell/Pascal/Volta (sm_52/sm_60/sm_70). sm_70 also means **no fp8 /
  FlashAttention-2 / SageAttention**; use `sdpa` attention and avoid `*_fast` fp8 paths in ComfyUI.
- **Keep GPUs under thermal limits** via power caps applied at boot by the `gpu-fan-control`
  service (Titan X idx0 200W, V100 idx1 200W, V100 idx2 225W — idx2 raised 2026-10-19 after its
  dual-fan shroud, ADR-0009; `power_limits` in
  `scripts/gpu-fan-control.config.json`, re-read live every 30 s, so a raw `nvidia-smi -pl`
  gets reverted: change caps via that file or the status dashboard); V100 HBM throttles ~85 °C. Maxwell GPU
  Boost 2.0 self-trims the Titan X to ~200W/~1126MHz at its 83 °C target regardless of a higher cap.
- **Clock is UTC, owner is US Eastern.** The machine runs `Etc/UTC` but the owner thinks in
  EST/EDT (~4–5 h offset). Any wall-clock scheduling (cron, timers, the quiet-hours window) must
  be timezone-aware — e.g. quiet-hours reads `QUIET_TZ=America/New_York`, not the system clock.
- **Host firewall (ufw, ADR-0028).** Containers can reach only host TCP
  `4000,8188,9000,9001,9002,9095,9120,9130`; every other host port is **rejected** for them. A new
  container→host dependency must be added to `DOCKER_HOST_PORTS` in `scripts/setup-firewall.sh`
  **and** `scripts/verify-firewall.sh`, then the owner re-runs `sudo scripts/setup-firewall.sh`.
  Containers reach each other by Docker DNS name (`http://mcpo:8000/...`), never via the host
  IP/hostname. Check with `scripts/verify-firewall.sh`.
- **HF downloads:** use `/srv/ai/scripts/hf-dl download <repo> <path> --local-dir <dir>`
  (injects token from keyring, ~150 MB/s Xet). Don't use raw curl (throttled) or `HF_XET_HIGH_PERFORMANCE=1`.
- **Secure-canvas MCP bridges are localhost/mcpo-only (ADR-0026).**
  - `comfyui-mcp-secure` (`:9001`, injects the `:8189` login token) is kernel-filtered
    (unit `IPAddressAllow`) to localhost + the internal `mcp-secure` Docker net.
  - Only **mcpo** may join `mcp-secure`; it reaches the bridge at `172.31.250.1:9001`.
  - The aichat bridge (`:8808`) is loopback-only.
  - Don't attach containers to `mcp-secure` or add `:9001` clients without updating the
    filter. If the host LAN IP or that subnet changes, update the unit too.
  - Check with `scripts/verify-mcp-lockdown.sh`.
- **The status dashboard (`:9095`) needs the owner's sign-in (ADR-0027).**
  - Read-only `GET /status.json` / `/history.json` work without it from the host and
    containers (`curl -s 127.0.0.1:9095/status.json`).
  - `POST /actions/*` (service start/stop, power caps, fp16, quiet hours)
    needs a browser session + same-origin + CSRF token, so agents can't call it — hand
    those changes to the user, or use the underlying config/CLI path.
  - Only the owner sets the password (`server-status-service.py --set-password`); don't
    touch `/srv/ai/var/status-service/auth.json`.

## Serving stack (hybrid deploy — ADR-0006)
- **GPU/low-level tiers run NATIVE** (systemd/venv): llama.cpp + **llama-swap** router,
  the ComfyUI instances, (future) whisper STT. (vLLM was abandoned 2026-07-18, ADR-0004.)
- **llama.cpp build:** `src/llama.cpp/build/` is **b13237** (`e985837fb`) since 2026-12-13
  (ADR-0043; drop-in, `chat`/`coder-next` prefill about 3-4x, all V100 slots decode faster; needed for
  Qwen4). `scripts/build-llama.sh` builds and swaps it (always `src/llama.cpp`). Fallbacks, never pruned:
  `build.b11819-golden/` (previous, ADR-0030) and `build.b9850-golden/`; roll back with
  `mv build build.bad && cp -a build.b11819-golden build`, then unload + `llama-swap-mode.py set daily`.
  **Never pull a new upstream straight into production:** build it in a separate clone and A/B it
  with the real slot flags first (`docs/benchmarking.md`, `LLAMA_SERVER_BIN` / `LLAMA_BENCH_BIN`).
- **CPU app tier runs in Docker Compose** (`docker/docker-compose.yml`): **LiteLLM**
  (client-facing gateway `:4000`), Open WebUI (`:3000`), mcpo (MCP tools as OpenAPI, for Open
  WebUI/agents), SearXNG, filebrowser (`:8083`, file manager for ComfyUI media/models, ADR-0023), autoheal,
  and the **OpenClaw** (`:18789`) + **Hermes** (`:9119`/`:8642`) assistant gateways (ADR-0016).
  Qdrant/Postgres (RAG) are planned in `docs/architecture.md`, not deployed.
- **Model router:** `config/llama-swap.base.yaml` is the **canonical** source (matrix router,
  mgmt `127.0.0.1:9090`); the active `config/llama-swap.yaml` the service reads is **generated**
  from the base + a mode overlay (`config/modes/*.yaml`) by `scripts/llama-swap-mode.py` and is
  **gitignored**. Edit the **base**, then re-render with `llama-swap-mode.py set <mode>`.
  Every model launches through `scripts/gpu-preflight.py` (the `llama-server` macro), which asks an idle
  ComfyUI holding that card to release it first (ADR-0048).
  **LiteLLM (`docker/litellm/config.yaml`) must have a matching `model_list` entry for every model
  you want clients to see;** restart the `litellm` container after edits.
- **Serving modes (ADR-0015):** `daily` (balanced, every slot single-request),
  `heavy-coding` (interactive `coding` at full ctx + sub-agent pools: `chat` P=4 and `small` P=2,
  32k ctx/slot each), and `agentic` (autonomous throughput: `coding` P=2, `chat` P=8 at 24k/slot
  (was `gemma-26b` until 2026-12-13, ADR-0045), `small` P=2). Exact values: `config/modes/*.yaml`.
  Switch with `scripts/llama-swap-mode.py set <mode>` (no restart — `-watch-config` reloads) or the
  `llama-swap-mode` MCP (`set_mode`). `list` / `current` / `show <mode>` to inspect.
- **`manual` mode (ADR-0060):** each GPU keeps the model the owner loaded on it, or stays empty. Requests for any other
  model fail with HTTP 500, on purpose. `llama-swap-mode.py cards` / `load <model>` / `unload <gpu>`. If the mode is
  `manual`, don't switch modes or cards to get your model; ask the owner.
- **Model roster** (see `config/llama-swap.base.yaml` for exact args): `coding` (Qwen3.8-27B Q6_K
  **+ MTP** self-spec decode, 160k ctx, idx1), `chat` (Qwen4-35B-A3B MoE UD-Q4_K_XL **+ MTP** + Q8_0
  engram, 192k ctx, vision, idx2; replaced Qwen3.6-35B-A3B 2026-12-13, ADR-0042; llama-swap alias
  `qwen4`; LiteLLM virtual `qwen4-high` = `chat` at effort high), `big` (Qwen3.8-27B UD-Q8_K_XL **+ MTP**, dual-V100, 256k), `small` + `small-uncensored`
  (idx0 Titan X stopgap; MTP only on `small-uncensored`; `small` = Qwen4-35B-A3B with experts in host RAM, thinking off,
  128k ctx, ~25 t/s, ADR-0046; `small-uncensored` = the same layout with the Heretic v3 weights of `chat-uncensored`, ADR-0059,
  Gemma-4-12B uncensored at 32k until 2026-12-26; `small` was Gemma-4-12B
  until 2026-12-14 and named `fast` until 2026-08-24), `flash`
  (Qwen3.8-Flash-Next 125B MoE UD-Q4_K_XL on the **Strata** engine, `config/strata/flash.json`,
  dual-V100, 512k ctx, ~90 s load, ADR-0033; the long-running agentic coder and plan-build's default
  implementer since `coder-next` was retired 2026-12-13, ADR-0044), `chat-uncensored` (Qwen4-35B-A3B
  Heretic v3 UD-Q4_K_XL, same layout/flags as `chat` but on idx1, evicts `coding`; replaced the Qwen3.6
  `chat-uncensored-q6` 2026-12-14, ADR-0047).
  The Gemma comparison slots `gemma-31b`/`gemma-26b` were retired 2026-12-13 (ADR-0045).
  Most Qwen3 models are **reasoning** models (thinking phase) — give generous `max_tokens`.
  The Qwen3.8 `coding`/`big` slots are pinned to `reasoning_effort=medium` in the base config
  (the template default `xhigh` balloons to 40k+ reasoning tokens on codegen and truncates).
  `chat` (Qwen4) is pinned to `low` (its template has no `medium`). Turn its thinking off with
  `reasoning_effort: "none"`: `enable_thinking: false` plus the pin gives HTTP 500. The LiteLLM hook
  adds `"none"` for you.

## Testing a config change
- llama-swap runs with `-watch-config` (auto-reloads YAML). Edit `config/llama-swap.base.yaml`,
  validate with `python3 -c "import yaml; yaml.safe_load(open('config/llama-swap.base.yaml'))"`,
  re-render with `python3 scripts/llama-swap-mode.py set <current-mode>`, then load a model via
  `curl 127.0.0.1:9090/v1/chat/completions` and check fit with `nvidia-smi`.
- After testing, **restore the daily models** (`coding` + `chat` + `small`) with
  `scripts/llama-swap-mode.py set daily` (warms the trio).

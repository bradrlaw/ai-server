# AI Server — Serving Architecture (design doc)

Companion to **ADR-0010** (overall architecture). ADRs capture *decisions*; this doc
holds the *detail*: topology, GPU/VRAM budget, the model→backend routing table,
component run-as matrix, tooling alternatives, and the phased rollout. Living
document — update as the build proceeds.

Related ADRs: 0004 (llama.cpp primary; vLLM dropped), 0005 (GPU split), 0006 (hybrid deploy),
0007 (LiteLLM gateway), 0008 → 0029 (coding model: Qwen3.6 → Qwen3.8-27B), 0009 (fan/power),
0010 (this arch), 0011 (MCP hosting), 0012/0013/0024 (ComfyUI + its three instances),
0015 (serving modes), 0016 (OpenClaw + Hermes), 0017 (P100 death → Titan X stopgap),
0018 (GPU upgrade eval). Full list: [adr/README.md](adr/README.md).

## Contents

- [1. Topology](#1-topology)
- [2. GPU allocation & VRAM budget](#2-gpu-allocation--vram-budget)
- [3. Model → backend routing (LiteLLM) — draft](#3-model--backend-routing-litellm--draft)
- [4. Component run-as matrix (ADR-0006 hybrid)](#4-component-run-as-matrix-adr-0006-hybrid)
- [5. Tooling options (primary → alternatives)](#5-tooling-options-primary--alternatives)
- [6. Phased rollout](#6-phased-rollout)
- [7. Open questions / to validate](#7-open-questions--to-validate)

## 1. Topology

```mermaid
flowchart TD
    subgraph Access["Access"]
        A1["VS Code + Copilot"]
        A2["Copilot CLI"]
        A3["opencode / pi"]
        A4["Chat channels"]
        A5["Voice"]
        A6["Autonomous agents"]
    end

    subgraph Frontends["Frontends"]
        OWUI["Open WebUI<br/>(browser chat / RAG)"]
        OC["OpenClaw + Hermes gateways<br/>(multi-channel + voice,<br/>containers, UI :18789 / :9119)"]
        CH["Coding harnesses<br/>(opencode / pi / OpenHands)"]
    end

    A1 --> CH
    A2 --> CH
    A3 --> CH
    A6 --> CH
    A4 --> OC
    A5 --> OC

    EDGE["Caddy / Traefik (TLS)<br/>· Tailscale (remote)"]
    OWUI --> EDGE
    OC --> EDGE
    CH --> EDGE

    LL["LiteLLM<br/>one OpenAI URL · model routing<br/>· virtual keys + budgets · logging → Langfuse"]
    EDGE --> LL

    subgraph Serving["GPU serving tier (native)"]
        LS["llama-swap<br/>V100 #1: 27B coding · V100 #2: Qwen4 35B-A3B chat<br/>· both V100: big (TP=2) · idx0: small"]
        AUX["Aux tier (planned, Phase 4)<br/>embeddings · STT · VLM caption · rerank"]
        CF["ComfyUI (burst)<br/>image/video on a V100 when coding idle"]
    end
    LL --> LS
    LL -.-> AUX
    LL --> CF

    subgraph AppTier["App tier (containers)"]
        DATA["Data: Qdrant · Postgres · object/file store"]
        ORCH["Orchestration: n8n · Prefect · Immich"]
        OBS["Observability: Langfuse · Prometheus · Grafana · DCGM"]
    end
    LS -.-> DATA
    LL -.->|logs| OBS
    ORCH -.-> LL
```

## 2. GPU allocation & VRAM budget

Power caps (ADR-0009): V100 idx1 175W, idx2 225W (dual-fan shroud, 2026-10-19), idx0 200W. Caps don't affect VRAM.

| GPU | Idx / bus | Primary role | Resident VRAM (typical) | Spare |
|-----|-----------|--------------|-------------------------|-------|
| V100 #1 | 1 / bus03 | Qwen3.8-27B **coding** (Q6_K + MTP, 160k ctx) | ~30.7 GB (q8_0 KV, MTP) | ~1.3 GB |
| V100 #2 | 2 / bus04 | Qwen4-35B-A3B **chat** (UD-Q4_K_XL + MTP, 192k ctx; engram in host RAM) | ~30.8 GB (q8_0 KV, MTP) | ~1.2 GB |
| both V100 | 1+2 | *Occasional* big/high-quant (TP=2 `-sm layer`) | preempts the two above | — |
| GTX Titan X 12 GB (stopgap) | 0 / bus01 | **Qwen4-35B-A3B `small`** (always-on, routed experts in host RAM, 128k ctx/slot, no MTP) | ~6.9 GB at 128k; 9.1 GB with 2 × 128k slots | ~3 GB |

**idx0 is a stopgap.** The Tesla P100-16GB died on 2026-07-27 (HBM2 ECC failure,
[ADR-0017](adr/0017-p100-hbm-ecc-death-titan-x-stopgap.md)). A spare 12 GB GTX Titan X (Maxwell,
sm_52) replaced it. `small` runs without MTP; `small-uncensored` uses it ([ADR-0059](adr/0059-small-uncensored-qwen4-heretic.md)). Since 2026-12-14 `small` is
Qwen4-35B-A3B (`--reasoning-budget 0`) with all routed experts in host RAM (`--cpu-moe`,
[ADR-0046](adr/0046-small-qwen4-experts-in-ram.md)): ~25 t/s, ~240 t/s prefill, 128k ctx. Until
then it was the dense Gemma-4-12B QAT at 32k. That leaves **no room for the aux mix below**.

**Planned aux budget (Phase 4; needs a 16 GB+ idx0 card — co-resident, on-demand):** this was sized
for the P100. It applies again only when a 16 GB+ card returns to idx0
([ADR-0018](adr/0018-gpu-upgrade-eval-16-32gb.md)); until then aux services would need a V100
spare slot or the CPU.

| Service | Model (example) | VRAM |
|---------|-----------------|------|
| Embeddings | BGE-M3 / Qwen3-Embedding | ~1–2 GB |
| STT (real-time) | faster-whisper distil-large-v3 / medium | ~2–4 GB |
| VLM captioner | small VLM (image metadata) | ~4–6 GB |
| Reranker (optional) | bge-reranker-base | ~1 GB |
| **Total** | | **~8–12 GB (fits 16 GB)** |

Notes:
- Measured throughput (llama.cpp, under 175W): 27B dense ~25 tg t/s; 35B-A3B ~97–102
  tg t/s (Q4_K_M single V100); Q6_K_P needs both V100s (~93 tg t/s). See `server-setup.md`.
- Co-residency = separate processes sharing a GPU; VRAM partitioned, compute
  time-sliced. Fine for an intermittent aux mix; avoid two hot LLMs on one card.
- A 9B-class model won't co-reside with the full aux mix on a 16 GB idx0 card (too much
  VRAM) — run it on a V100 spare slot or as its own on-demand idx0 profile instead.

## 3. Model → backend routing (LiteLLM) — draft

| Client-facing model name | Backend | GPU | Notes |
|--------------------------|---------|-----|-------|
| `coding` (→ Qwen3.8-27B) | llama-swap → llama-server | V100 #1 | default for VS Code/CLI/opencode |
| `chat` (→ Qwen4-35B-A3B) | llama-swap → llama-server | V100 #2 | fast MoE; reasoning model (effort low) |
| `qwen4-high` (→ `chat` @ effort high) | LiteLLM virtual model | V100 #2 | same slot, deeper thinking |
| `big` (→ high-quant/large) | llama-swap **TP profile** | both V100 | preempts `coding`+`chat` |
| `small` (→ Qwen4-35B-A3B, experts in RAM) | llama-swap → llama-server | idx0 (Titan X stopgap) + host RAM | always-on, non-reasoning chat |
| `flash` (→ Qwen3.8-Flash-Next 125B MoE) | llama-swap → Strata | both V100 | long-running agentic coder; preempts `coding`+`chat` |
| `chat-uncensored` (→ Qwen4-35B-A3B Heretic v3) | llama-swap → llama-server | V100 #1 | uncensored `chat` twin (ADR-0047); evicts `coding` |
| `embeddings` *(planned)* | TEI/Infinity | idx0 (16 GB+ card) | RAG + Immich + Open WebUI |
| `whisper` (audio→text) *(planned)* | faster-whisper server | idx0 (16 GB+ card) | real-time STT |
| `caption` (image→text) *(planned)* | VLM captioner | idx0 (16 GB+ card) | image metadata pipeline |
| `rerank` *(planned)* | TEI/Infinity | idx0 (16 GB+ card) | RAG reranking |

Virtual keys: one per surface (Open WebUI, OpenClaw, Copilot, each family member,
each autonomous agent) with per-key budgets/rate limits → doubles as agent guardrails.

## 4. Component run-as matrix (ADR-0006 hybrid)

| Component | Run as | GPU |
|-----------|--------|-----|
| Fan/power control (ADR-0009) | native systemd | — (host `/sys`) |
| llama.cpp + **llama-swap** | native systemd | V100×2 (+ idx0 `small*`) |
| faster-whisper / embeddings / captioner / rerank *(planned)* | native venv | idx0 (16 GB+ card) |
| ComfyUI (image/video) | native venv | V100 (burst) |
| vLLM | **dropped 2026-07-18** (ADR-0004) | — |
| OpenClaw + Hermes | container (ADR-0016) | — |
| LiteLLM | container | — |
| Open WebUI | container | — |
| SearXNG (web search) | container | — |
| mcpo (MCP→OpenAPI proxy, ADR-0011) | container | — |
| Qdrant / Postgres | container | — |
| Immich | container (+ GPU ML worker) | GPU for ML (TBD) |
| n8n / Prefect | container | — |
| Langfuse / Prometheus / Grafana / DCGM | container | — |

**Idle power management (quiet hours).** The always-on `server-status` service keeps the idx0
`small` model warm and can run an optional overnight **deep-idle window**. At the window's start it
unloads the daily models and stops the ComfyUI units so the V100s fall out of P0 (~103 W → ~73 W).
At its end it restarts only the units it stopped and re-warms the daily set; in between, a request
still loads its model on demand. ⚠️ **The machine clock is `Etc/UTC`
but the owner is US Eastern**, so the window is evaluated in `QUIET_TZ` (e.g. `America/New_York`),
not the system clock — otherwise it fires ~5 h early. See
[server-setup.md](server-setup.md#quiet-hours-deep-idle-window).

## 5. Tooling options (primary → alternatives)

| Need | Primary | Alternatives |
|------|---------|--------------|
| Gateway | LiteLLM | — |
| LLM router/serving | llama.cpp + **llama-swap** | Ollama · vLLM (ran on the V100s but dropped 2026-07-18, ADR-0004) · SGLang · TGI |
| Family chat + web search | Open WebUI | LibreChat · AnythingLLM (search: SearXNG/Brave/Tavily) |
| Personal assistant (multi-channel/voice) | OpenClaw + Hermes (ADR-0016) | — |
| MCP tools hosting/inventory (ADR-0011) | mcpo (config = inventory; restart mcpo to apply edits) | native MCP stdio for coding harnesses |
| STT | faster-whisper | whisper.cpp · WhisperX · Wyoming (streaming) |
| TTS (later) | Piper (CPU) | Kokoro · XTTSv2 · OpenedAI-speech |
| Embeddings | TEI / Infinity | llama.cpp embeddings |
| Reranker | bge-reranker via TEI/Infinity | — |
| Vector DB | Qdrant | pgvector · Milvus · Chroma |
| RAG (docs) | RAGFlow / R2R | LlamaIndex/Haystack · Open WebUI built-in (parse: Docling/Unstructured) |
| Image library | Immich (CLIP search + faces) | + custom captioner → ExifTool metadata |
| Image/video gen | ComfyUI | A1111/Forge · SD.Next |
| Orchestration / agents | n8n + Prefect | Flowise/Langflow · OpenHands · Temporal |
| Observability | Langfuse + Grafana/Prometheus/DCGM | — |
| Runtime | Docker Compose + NVIDIA Container Toolkit | (app tier only) |

## 6. Phased rollout

1. ✅ **Foundation** — Docker + NVIDIA Container Toolkit; validate a GPU container.
   (llama.cpp/llama-swap stay native.)
2. ✅ **Core serving** — llama-swap (`coding` + `chat` on-demand, `big` TP=2 profile) →
   LiteLLM gateway → point Copilot CLI/VS Code at it (BYOK, verified tool-calling+streaming).
   - _Future — hybrid local/cloud model routing:_
     - **Copilot CLI `/subagents`** — assign delegated subagent tasks (explore, task-runner)
       to the local `coding` model while a frontier model drives; role-based, no new cost. Quick win.
     - **LiteLLM difficulty routing** — route simple prompts → local `coding`, hard prompts →
       frontier (BYOK own cloud key). Needs all traffic through LiteLLM + a classifier (RouteLLM,
       semantic-router, or a custom pre-call hook), since LiteLLM native routing is tag/cost/fallback,
       not semantic difficulty. Re-verify tool-calling+streaming through the gateway. Mini-project.
2b. **OpenClaw** — `npm install -g openclaw@latest` → `openclaw onboard` → point at
   LiteLLM → wire Telegram + Control UI behind Tailscale. (Node 24 already installed.)
3. ✅ **Family chat** — Open WebUI + web search (SearXNG) + accounts; **mcpo** for MCP
   tool hosting/inventory (ADR-0011).
4. **Aux** — embeddings + faster-whisper (validate real-time latency) + captioner. *Blocked on
   hardware:* planned for the P100, which died 2026-07-27; the 12 GB Titan X stopgap has no room
   beside `small` (§2).
5. **RAG** — Qdrant + ingestion (Docling) + retrieval for family docs.
6. 🟡 **Media** — **ComfyUI** ✅ (native venv, burst on V100 idx1; FLUX.1-dev fp8 +
   SDXL; headless web UI :8188; auto-frees the card via a `free_gpu` hook on generate).
   Immich photo library still to do.
   - _Future:_ **ComfyUI multi-GPU** — install `pollockjj/ComfyUI-MultiGPU` and expose
     both V100s (`CUDA_VISIBLE_DEVICES=1,2`) so large two-model workflows (e.g. Wan 2.2
     I2V high+low-noise 14B, ~28 GB combined) hold each model on a separate card instead
     of swapping per stage. Note: not tensor-parallel (no NVLink, PCIe PHB) — this is
     memory distribution, not faster single-step compute. Tradeoff: video gen would then
     evict BOTH daily LLMs (coding idx1 + chat idx2) via the free_gpu hook.
7. **Orchestration** — n8n/Prefect for batch culling/metadata + long-running agents.
8. **Observability** — Langfuse + Grafana/DCGM dashboards.

## 7. Open questions / to validate

- faster-whisper real-time latency on the idx0 card (whatever 16 GB+ card replaces the P100) —
  may need distil/medium.
- Immich ML worker on idx0 vs CPU — test.
- ~~vLLM Volta build + NCCL TP=2 under batched serving~~ — closed 2026-07-18: vLLM ran on the
  V100s but the track was dropped (ADR-0004).
- Reverse proxy choice: Caddy (auto-TLS, simplest) vs Traefik (label-driven).
- Whether the model router becomes load-bearing enough to warrant its own ADR.
- Image "style" batch-edit/culling definition — needs user's style criteria captured.

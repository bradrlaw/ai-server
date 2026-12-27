# ADR-0046: `small` becomes Qwen4-35B-A3B with its experts in host RAM

- **Status:** Accepted
- **Date:** 2026-12-14
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- `small` is the always-warm, non-thinking model on idx0. Copilot BYOK uses it for explore/search
  sub-agents, OpenClaw and pi use it, and the heavy-coding/agentic modes use it as a 2-slot pool.
- idx0 is the 12 GB GTX Titan X stopgap (Maxwell sm_52, [ADR-0017](0017-p100-hbm-ecc-death-titan-x-stopgap.md)).
  `small` was dense Gemma-4-12B QAT at 32k ctx: 19.3 t/s decode, 129 t/s prefill.
- `chat` became Qwen4-35B-A3B on 2026-12-13 ([ADR-0042](0042-qwen4-35b-a3b-evaluation.md)). The owner
  asked whether it could replace Gemma on idx0 too.
- **Quant policy:** Q4_K_XL/Q4_K_M or Q8 only. Unsloth's main weight shards:
  - UD-IQ1_S: 9.8 GB, UD-IQ1_M: 10.8 GB. These are the only ones under 12 GB, and both are excluded by policy.
  - UD-Q4_K_M: 23.7 GB, UD-Q4_K_XL: 24.7 GB, Q8_0: 48.5 GB. None of these fit.
- The UD-Q4_K_XL file `chat` already uses, measured:
  - routed experts: 20.4 GiB across 41 layers (0.55 GiB per layer, 8 of 256 active per token);
  - everything else: 2.6 GiB;
  - KV: small, because only one layer in four has full attention, with 2 KV heads.

## Decision
- `small` serves the same UD-Q4_K_XL weights and Q8_0 engram as `chat`, with `--cpu-moe`:
  - All routed experts stay in host RAM.
  - Attention, shared experts, embeddings, KV and the mmproj stay on the Titan X.
- ctx 131072 at P=1 in daily. The heavy-coding and agentic overlays run P=2 at 262144 (128k per slot).
- **Thinking is off by default** (owner's choice, like the Gemma `small`), via `--reasoning-budget 0`.
  - Qwen4's template rejects `--reasoning-effort none` and `off` for plain requests (HTTP 500).
  - The budget works for every request shape tested, including Open WebUI's `enable_thinking: false` tasks.
  - Side effect: a per-request `reasoning_effort` is ignored. Use `chat` or `qwen4-high` for thinking.
- **No MTP:** the `draft-mtp` path crashed on the Maxwell card with Gemma. It works with Qwen4 (tested 2026-12-27 on
  `small-uncensored`, [ADR-0059](0059-small-uncensored-qwen4-heretic.md) addendum); `small` does not use it yet.
- `small-uncensored` stays Gemma-4-12B uncensored at 32k. It is still mutually exclusive with `small` on idx0.

## Results (b13237, 2026-12-14)
| | Gemma-4-12B (old `small`) | Qwen4, all experts in RAM |
|---|---|---|
| Decode, single stream | 19.3 t/s | 24.5–26.2 t/s |
| Prefill, 14.5k-token prompt | 129 t/s | 230–250 t/s (ubatch 2048; 1024: 210, 512: 149) |
| P=2, both busy | – | 19 t/s each, 37 t/s total |
| Tool-call suite | 28/30 | 45/45 production config, 3.1 s/call (44/45 with effort low on the test server) |
| VRAM | 8.9 GB at 32k | 6.9 GB at 128k; 9.1 GB at 2 × 128k with the mmproj |

- **Experts on the GPU barely help:** keeping 8–13 expert layers there (`--n-cpu-moe 28–33`)
  reached only 25.6–27.6 t/s at 9.7–10.8 GB, so they are not worth the VRAM.
- **No contention with `chat`:** it decoded 96.8 t/s alone and 96.1 t/s while `small` decoded at the
  same time (25.1 t/s).
- **Vision:** works; a 2-sentence description took 12.2 s.
- **RAM:** the process RSS is about 26 GB. It is mostly file-backed and shared with `chat`; about 103 GB stayed available.
- **Data:** `docs/data/qwen4-small-idx0-20261214/`.
- **These numbers were taken with XMP on.** XMP was turned off on 2026-12-14 because it flipped bits
  ([ADR-0035](0035-kernel-crash-hardening.md) addendum). Re-measured with XMP off (RAM at 2133 MT/s, same
  production config):
  - Decode is 22.5–23.3 t/s over 3 × 500 tokens, about 9% slower than 24.5–26.2.
  - Prefill is unchanged: 233–235 t/s on a 14.1k-token prompt.

  Decode streams about 0.5 GB of expert weights from RAM per token, so it follows RAM bandwidth. Prefill
  runs on the GPU and doesn't.

## Consequences
- The same model family as `chat`, so tool calling and answers are much stronger than Gemma 12B,
  and decode is about 30% faster.
- **Prefill is still slow (~240 t/s).** A cold 100k-token prompt takes about 7 minutes before the
  first token. Prompt caching keeps later turns fast.
  - Copilot BYOK's `small` prompt budget is 118784.
  - OpenClaw and pi advertise 131072.
  - Lower these if cold long prompts become a problem.
- **Page cache matters:** decode reads about 0.5 GB of expert weights per token from RAM. If memory pressure evicts the
  page cache (for example during a large `flash` or ComfyUI run), `small` slows until it is cached again.
- The status-service keeper still re-warms `small` whenever idx0 is empty (every 60 s). Ad-hoc tests
  on idx0 must account for it: one probe here OOMed because Gemma had been re-warmed.
- **Rollback:** restore the previous `small` block from `git show e09ef69:config/llama-swap.base.yaml`
  (Gemma weights are kept in `models/gemma-4-12b`), the overlays' `small` ctx (65536), and the client
  context windows (32768). Then run `llama-swap-mode.py set daily`.
- **With a 16 GB+ card at idx0:** keep Qwen4, move expert layers onto the GPU with `--n-cpu-moe N`, and
  retry the MTP draft. The Gemma-4-26B-A4B restore notes in ADR-0017 are superseded.

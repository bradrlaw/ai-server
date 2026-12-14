# ADR-0045: Retire the Gemma comparison slots; `agentic` mode pools on Qwen4 `chat`

- **Status:** Accepted
- **Date:** 2026-12-13
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
Two Gemma 4 models were served as V100 slots:
- `gemma-31b`: Gemma-4-31B dense, QAT UD-Q4_K_XL plus an MTP draft, idx1.
- `gemma-26b`: Gemma-4-26B-A4B MoE, idx2.

Both were added in July 2026 as comparison models. `gemma-26b` was also the `agentic` mode's 8-slot throughput pool ([ADR-0015](0015-llama-swap-serving-modes.md)), and that mode evicted `chat` to run it.

Since then the roster has moved to Qwen3.8-27B (`coding`/`big`), Qwen3.8-Flash-Next (`flash`) and Qwen4-35B-A3B (`chat`, [ADR-0042](0042-qwen4-35b-a3b-evaluation.md)). The owner asked whether the Gemmas still have a role.

Published comparisons. These are aggregator figures, and the sources disagree:
- **Where Gemma 4 31B leads or ties:**
  - Multilingual (non-Chinese): 88.4% on MMMLU.
  - LMArena text Elo: 1443 vs 1438 for Qwen3.8-27B, effectively a tie.
  - One aggregator's reasoning, maths and multimodal sub-scores: 58/62/64 vs 51/56/62 for Qwen4-35B-A3B.
  - Token efficiency: Artificial Analysis measured about 2.5× fewer output tokens than Qwen at a similar index.
- **Where it trails:**
  - Agentic and coding: Qwen3.8-27B and Flash-Next lead on every agentic lane.
  - Knowledge: 34 vs 47 for Qwen4.
  - EQ-Bench creative writing: 1369 (31B) and 1305 (26B) vs 1671 for Qwen3.8-27B.
- **Local evals:**
  - GSM8K: `gemma-31b` 98% (the same as `coding`), `gemma-26b` 95%.
  - The code evals are saturated and don't separate the models.
- **Usage:**
  - Open WebUI history: no chats used either Gemma slot.
  - No agent, OpenClaw or Hermes config referenced them.

`agentic` pool A/B on b13237, 2026-12-13:
- Setup: 16 code-summary tasks with about 5.5k-token prompts, 8 at once, each model's default reasoning.
- Slots were also filled with 8 long prompts to find peak VRAM.

| Pool | Tasks/min (cold) | Tasks/min (warm prompt cache) | Completion tokens/task | Peak idx2 VRAM (8 full slots) | Tool suite |
|---|---:|---:|---:|---|---|
| `gemma-26b` P=8, 131072 ctx (current) | 8.1 | 7.2-9.0 | ~1150 (thinks) | 22.3 GB (14k prompts) | 43/45, 3.0 s/call |
| `gemma-26b` P=8, thinking off | 21.8 | 30.6 | ~115 (terse) | 22.3 GB | - |
| `chat` P=8, 131072, no MTP | 15.4 | 32.8 | ~290 | 26.7 GB (13k) | - |
| `chat` P=8, 131072, MTP | 16.6 | 39.1 | ~270 | 28.4 GB (13k) | - |
| **`chat` P=8, 196608, MTP** | **16.6** | - | ~285 | **29.9 GB (20k)** | **42/45, 1.6 s/call** |

On b13237, MTP still helps Qwen4 at P=8. It was off for the old Qwen3.6 pools, where it did not scale. A single stream reached 96 tok/s.

## Decision
- **Retire `gemma-31b`.**
  - Remove it from llama-swap: the model block, matrix var `x`, and sets `gq`/`gg`.
  - Remove it from LiteLLM and the clients.
  - Move its weights to `models/cold/gemma-4-31b` (bulk HDD) for re-runs.
- **Retire `gemma-26b` as a served slot.**
  - Remove it from llama-swap (var `y`, set `qg`), LiteLLM and the clients.
  - Its weights stay in `models/gemma-4-26b-a4b`: they are the model (and MTP draft) `small` returns to when a 16 GB+ card is back in idx0 ([ADR-0017](0017-p100-hbm-ecc-death-titan-x-stopgap.md)).
- **`agentic` mode pools on `chat`:**
  - Qwen4 at P=8 with the base 196608 ctx (24k per slot), MTP on, `concurrencyLimit` 16.
  - Residency is the daily set `qq`, so entering or leaving `agentic` no longer evicts `chat`.
  - `coding` P=2 and `small` P=2 are unchanged.

## Consequences
- Positive:
  - About 2× more agent tasks per minute (cold), and each slot gets 24k instead of 16k.
  - Tool calls take about half the time.
  - The agent pool is now a model that is stronger on published benchmarks.
  - Family chat on `chat` keeps working in `agentic` mode, and switching modes doesn't swap idx2.
  - Two fewer slots to maintain.
- Negative / trade-offs:
  - The agent pool and interactive chat now share one llama-server. A burst of 8 agent requests queues chat users behind it (`concurrencyLimit` 16).
  - Peak VRAM goes from 22 to about 30 of 32 GB with all slots full: measured, but less headroom.
  - Prefill is slower than Gemma's (cold 16-task wall 57.7 s vs 44 s for Gemma with thinking off). Prompt caching more than makes up for it on repeated agent contexts.
  - No dense Gemma is served for multilingual work or a second opinion. Restore from `models/cold/gemma-4-31b` if needed.
- Follow-ups:
  - ComfyUI units (`comfyui-open`/`-qwen`/`-secure.service`) still list `gemma-26b`/`gemma-31b` in `FREE_GPU_KEEP`. Unknown names are harmless. Clean them up after PR #99 merges to avoid conflicts.
  - Open WebUI may still show the two models until its model list refreshes.

## Alternatives considered
- **Keep `gemma-26b` as the agent pool with thinking off.** It is fast (21.8 tasks/min cold), but the answers are terse and the model is weaker on every published coding, agentic and knowledge measure.
- **Keep `gemma-31b` for multilingual / human-preference chat.** Its edge is small (MMMLU about +2.5, Arena a tie) and nobody used it. The cold weights keep it one config block away.
- **`chat` P=8 at 131072 (16k/slot).** It leaves 1.5 GB more headroom at the same speed. 24k per slot was chosen because agent tool loops grow, and the full-slot test fits.

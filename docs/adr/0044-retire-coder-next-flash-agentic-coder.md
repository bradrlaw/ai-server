# ADR-0044: Retire `coder-next`; `flash` becomes the long-running agentic coder

- **Status:** Accepted
- **Date:** 2026-12-13
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
`coder-next` (Qwen3-Coder-Next 80B-A3B, UD-Q4_K_XL) was the model for longer-running agentic coding:
- non-thinking;
- 256K context, split over both V100s at `--parallel 2` (131072 per slot);
- loaded on demand from the HDD cold tier (49.6 GB, about 5 min cold load, ttl 300);
- the default implementer of the plan-build MCP (`plan_and_build`, `implement_spec`).

Since then, three newer models have arrived. All of them are reasoning models:
- `flash`: Qwen3.8-Flash-Next 125B MoE on the Strata engine ([ADR-0033](0033-flash-next-strata-in-llama-swap.md));
- `big`: Qwen3.8-27B UD-Q8_K_XL;
- `chat`: Qwen4-35B-A3B ([ADR-0042](0042-qwen4-35b-a3b-evaluation.md)).

The owner asked which of them should replace `coder-next`. We decided from published benchmarks rather than a new local eval. A local 5-eval × 3-run harness was written and then stopped before it ran.

Published results. The sources are vendor model-card runs plus Artificial Analysis (AA). Harnesses differ between vendors, so compare within a row, not across rows.

| Benchmark | Coder-Next | Flash-Next (`flash`) | Qwen4-35B-A3B (`chat`) | Qwen3.8-27B (`coding`/`big`) |
|---|---:|---:|---:|---:|
| SWE-bench Pro (vendor) | 42.7-44.3 | **62.5** | - | 61.7 |
| DeepSWE (vendor) | - | 58.7 | **61.8** | 42.2 |
| AA Terminal-Bench 4.1 | - | **24.2** | 21.2 | 5.6 |
| AA FrontierCode | - | **27.1** | 16.1 | 14.9 |
| AA Intelligence Index v5 | not listed (about #93/148 on an older version) | **28** | 25 | 20 |

Our own evaluations of `flash` already covered:
- Strata Q4_K_XL:
  - code evals: 13 of 15 runs scored 100%;
  - GSM8K: 0.99;
  - needles: OK up to 500K;
  - soak: 30 minutes, 286 requests, 0 failures;
  - tool-call suite: 30/30.
- Decode speed: about 70-95 tok/s on both V100s. That is about the same as `coder-next` (about 77-80 tok/s) while the model is 1.5× larger.

## Decision
- **Retire `coder-next`.**
  - Remove it from `config/llama-swap.base.yaml`: the model block, matrix var `n`, its evict cost, and set `cn`.
  - Remove it from LiteLLM and from all client templates:
    - Copilot BYOK;
    - pi;
    - aichat;
    - OpenClaw (which never listed it).
  - Keep the weights in `models/cold/qwen3-coder-next` for rollback.
- **`flash` is the long-running agentic coder.**
  - It is the default `coder_model` of the plan-build MCP's `plan_and_build` and `implement_spec`. The `fast_*` tools keep `coding`.
  - The `plan_and_build` planner stays `big`.
- **The implementation output budget is now configurable.**
  - `PLAN_BUILD_IMPL_MAX_TOKENS` defaults to 65536. The old fixed value was 8000.
  - A truncated implementation is now flagged in the tool output.
  - The coders think before they write code. A live `implement_spec` on `flash` (effort high, cold load included) took 443 s and used 28.9k completion tokens. The code itself was about 17 KB, so 8000 tokens would have stopped it during the thinking phase.
- **`chat` / `qwen4-high` remain the lighter agentic option.** They stay resident, so there is no swap, and Qwen4 tops DeepSWE.

## Consequences
- Positive:
  - The strongest coder on the published agentic benchmarks is now the default for long jobs.
  - Context goes from 131K per slot to 512K.
  - It loads from NVMe in about 90 s instead of about 5 min from the HDD.
  - `flash` stays loaded for 2 h (ttl 7200) instead of 5 min.
  - There is one fewer model to maintain.
- Negative / trade-offs:
  - `flash` is a reasoning model, so a job spends more tokens than on non-thinking `coder-next`. Use `flash@low` / `flash@medium` (or the BYOK `flash-low` entries) for routine edits.
  - Strata gets no batching gain. Four concurrent clients reached about 66 tok/s in total, so a main agent and a subagent share throughput instead of getting a slot each.
    - Its conversation cache (4 slots of 16K+ tokens) avoids re-prefilling each other's prompt prefix.
  - Strata is a second engine with less soak time than llama.cpp.
  - `flash` pins about 72 GiB of host RAM while it is loaded.
  - Like `big`, it evicts `coding` + `chat`.
- Follow-ups / things to watch:
  - Owner: run `sudo systemctl restart plan-build-mcp`. The `:9100` service still runs the old script. mcpo (Open WebUI) was restarted and already defaults to `flash`.
  - Delete `models/cold/qwen3-coder-next` (49.6 GB on the bulk HDD) once nobody misses it.
  - Rename `coder-next` / any stale label in Open WebUI's model display names if one remains.
  - Historical benchmark scripts still list `coder-next` (`parallel-sweep.py`, `roster-gsm8k-eval.sh`, `eval-run-copilot.py` budgets). They are kept for re-running old comparisons from the cold weights.
  - A few ComfyUI unit/hook comments still say `big`/`coder-next` for the dual-card models (`comfyui*.service`, `comfyui-free-gpu-node.py`). The behaviour is the same for `flash` (dual-card, evicted on generate). Fix them after PR #99 merges to avoid conflicts.

## Alternatives considered
- **`big` (Qwen3.8-27B Q8) as the coder.** Its SWE-bench Pro score is close to `flash`, but it is much weaker on Terminal-Bench and FrontierCode. It also decodes at about 38 tok/s, roughly half of `flash`, and it is already the planner.
- **`chat` / Qwen4-35B-A3B.** It is the best DeepSWE result and stays resident with no swap. However, its 192K context and its weaker results on Terminal-Bench, FrontierCode and the AA index make it the lighter option rather than the long-job coder.
- **Keep `coder-next`.** It is non-thinking, but it scores about 18-20 points lower on SWE-bench Pro and has the slowest cold load.
- **Run the local 5-eval comparison first.** The owner preferred the published data. The `flash` evals from ADR-0032/0033 already cover our harness.

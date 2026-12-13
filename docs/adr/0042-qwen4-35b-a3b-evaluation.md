# ADR-0042: Qwen4-35B-A3B evaluation: trial it as the `chat` slot

- **Status:** Accepted. Qwen4-35B-A3B **is the `chat` slot since 2026-12-13** (see the addendum "Promoted to `chat`"); Qwen3.6-35B-A3B is retired to the cold tier.
- **Date:** 2026-12-13
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
Qwen released the Qwen4 family on 2026-12-03. **Qwen4-35B-A3B** is the only open-weight model so far.
Qwen4-27B is announced but not on Hugging Face, and Qwen4-Max is API-only. The owner asked how the
35B-A3B compares with all three of our general slots: `chat` (Qwen3.6-35B-A3B), `coding` (Qwen3.8-27B)
and `flash` (Qwen3.8-Flash-Next on Strata, [ADR-0032](0032-qwen3.8-flash-next-strata-evaluation.md)).

The model:
- Architecture `qwen4exp`, the same family as Flash-Next: Gated DeltaNet plus Qwen Sparse Attention,
  hyper-connections, and 256 experts (about 3B active per token).
- A 20B-parameter n-gram "engram" table (per-layer token embedding, kept in host RAM), plus a built-in
  MTP head, vision, 1M context and the Apache-2.0 licence.
- Thinking is on by default. `reasoning_effort` takes `xhigh`, `high` (default), `low` or `off`.

Constraints:
- **Quant policy:** Q4_K_XL/Q4_K_M or Q8 only, so the candidate is **unsloth UD-Q4_K_XL** (24.7 GB main shard
  plus an 11.5 GB engram shard). Q8_0 (38.2 GB plus 21.8 GB) does not fit one V100 and was not tested.
- **llama.cpp version:** production llama.cpp (b11819) is about 1,400 commits older than the Qwen4 fixes
  upstream, so a separate build was used.

## Method
- **Build:** upstream llama.cpp b13237 (`e985837fb`) in its own clone, `src/llama.cpp-qwen4`, with the
  production arch list. The production `src/llama.cpp` was not touched.
- **Hardware:** one V100 (idx2) with `chat` unloaded. Context 192K, q8_0 KV and ub 2048.
  - `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU` keeps the engram in RAM.
  - Built-in MTP draft (`--spec-type draft-mtp --spec-draft-n-max 2`).
  - Exact command: `docs/data/qwen4-35b-a3b-20261213/harness/serve.sh`.
- **Harness:** the same one used for the baselines:
  - `flash-bench.py` speed / prompt / needle;
  - GSM8K n=100 via `lm-eval-run.sh`;
  - the five `evals/` code tasks × 3 runs (temp 0.7, top_p 0.95, top_k 20, 32K max tokens);
  - the 30-call tool suite.
- **Baselines:** `chat` and `coding` were re-measured the same day through llama-swap on production b11819.
  `flash` numbers come from ADR-0032.

## Results

| | Qwen4-35B-A3B Q4_K_XL | `chat` Qwen3.6-35B-A3B | `coding` Qwen3.8-27B | `flash` (Strata, 2× V100) |
|---|---|---|---|---|
| GPUs | 1× V100 | 1× V100 | 1× V100 | 2× V100 |
| Context that fits | **192K** (256K at ub 512) | 96K | 160K | 512K (1M tested) |
| Decode short / code (tok/s) | 113 / 120 | 122 / 148 | 43 / 57 | 72-78 / 94 |
| Prefill at 8K / 32K / 87K (tok/s) | **2,363 / 2,296 / 1,610** | 1,126 / 1,006 / 794 | 939 / 770 / 526 | about 1.0-1.5K |
| GSM8K n=100 (strict / flexible) | 0.99 / 0.99 | 0.99 / 0.99 | 0.92 / 0.99 | 0.99 / 0.99 |
| Code evals, 4 non-dungeon tasks | 11 of 12 runs at 100% | 3 of 4 (1 run each) | 3 of 4 (1 run each) | 10 of 12 |
| Code eval, dungeon (32K cap) | **0 of 3** at `high`; 3 of 3 at `low` | 1 of 1 | 1 of 1 | 2 of 3 |
| Tool-call suite | 29/30 | 29/30 | 30/30 | 30/30 |
| Real-text needles | 8/9 (30K-146K) | not run | not run | 11/12 (128K-500K) |
| Mean completion tokens, code evals | 17.2K | 12.9K | 12.3K | 13.0K |

Notes:
- **MTP depth:** decode without MTP is 77/78 tok/s. n-max 1 gives 96/106, n-max 2 gives 113/120,
  and n-max 3 gives 112/132. n-max 2 is the better all-round setting; n-max 3 helps only on code.
- **Long context:** decode falls to 50 tok/s at 175K (prefill 1,088 tok/s, TTFT 161 s).
  - Sparse attention likely runs dense on sm_70, as with Flash-Next.
  - VRAM is 28.7 GB at 128K and 30.7 GB at 192K. 256K needs `--ubatch-size 512` (29.8 GB).
- **Dungeon:** at the default `high` effort, all three runs spent their 32K tokens thinking (80-125K
  characters) and were cut off before finishing the file.
  - At `reasoning_effort=low`, 3 of 3 runs scored 100% using 14-20K tokens.
  - At `high` with a 64K budget, 2 of 2 scored 100% using 31-47K tokens.
  - So this is token cost, not capability.
- **Other misses:**
  - Logic r2 (91.7%) is the same checker keyword miss that Flash had.
  - The tool miss used `run_shell` to write a file instead of `write_file`.
  - The needle miss (90K, depth 0.1) is a "cannot provide the passphrase" refusal: the same
    prompt-injection defence seen with Flash-Next, not a retrieval failure.
- **Smoke tests:** thinking on and off, a tool call and vision (mmproj-F16) all passed.

## Decision
**Qwen4-35B-A3B is the recommended candidate for the `chat` slot, pending a live trial.** It matches
or beats `chat` on every quality test so far. It has about 2× the prefill speed and twice the context on the same
single V100, at about 10-20% lower decode. It does not replace:
- `coding`: Qwen4 is about 2.5× faster and scored as well here, but the 27B dense model is still the
  long-session coding baseline until a real-workload trial says otherwise;
- `flash`: still the only slot past about 200K context.

Nothing is wired into production by this ADR. The trial needs these steps, each approved by the owner:
1. **Upgrade production llama.cpp** to a build with the Qwen4 fixes, with the same A/B process as ADR-0030.
   **Done 2026-12-13:** b13237 (`e985837fb`, the eval build) is in production; see
   [ADR-0043](0043-llama-cpp-b13237-update.md). b11819 cannot load the model (`unknown pre-tokenizer type: 'qwen4'`).
   - Build in a separate clone.
   - Re-measure `coding`, `chat` and `small` with the real slot flags.
   - Keep `build.b9850-golden` for rollback.
2. **Add a Qwen4 entry** to `config/llama-swap.base.yaml` (idx2, 192K, flags as in `serve.sh`) and a
   matching `docker/litellm/config.yaml` entry.
   **Done 2026-12-13** as the `qwen4` slot (see the addendum below).
   - Trial it under its own name first, then swap it in as `chat`.
   - The `heavy-coding` and `agentic` overlays size `chat` pools; re-fit those.
3. **Default effort:** set `reasoning_effort` to `low` or `medium` for the slot, as the Qwen3.8 slots
   are pinned to `medium`. At `high`, long code tasks run past a 32K budget.
   **Done 2026-12-13:** pinned to `low`. The template has no `medium`.

## Consequences
- **Positive:**
  - It's faster to first token on long prompts and has twice the context of today's `chat` on the same card.
  - Quality is equal on GSM8K, tools and the code tasks.
  - The licence is Apache-2.0.
  - Vision is built in, with the same mmproj approach as `chat`.
- **Negative / trade-offs:**
  - It uses more thinking tokens at the default effort (about 17K vs 13K on the code tasks).
  - Decode is 10-20% lower than `chat`.
  - The engram needs about 11.5 GB of host RAM per loaded copy (mmap; page cache).
  - It needed the production llama.cpp upgrade first (done 2026-12-13, ADR-0043).
- **Watch:**
  - **Disabling thinking:** llama-server injects `enable_thinking=true`, so passing
    `chat_template_kwargs {"reasoning_effort": "off"}` fails with HTTP 500 ("Conflicting thinking settings").
    Use `{"enable_thinking": false}`. The LiteLLM `custom_hooks.py` thinking-off path (Open WebUI
    `### Task:` calls) must send that form for this model. Top-level `reasoning_effort` (`low`, `xhigh`)
    is accepted.
  - The server warns that reasoning-preserve is enabled (`preserve_thinking` defaults to on in the
    template). Watch long multi-turn chats for context growth.
  - Long-context decode falls to about 50 tok/s at 175K.
  - **Not tested:**
    - concurrency (P>1);
    - a Copilot BYOK agent session;
    - a Q8 build (it would need both V100s);
    - the Q8_0 engram swap (`--ple`; Unsloth reports about 6% lower KLD). **Tested and adopted
      2026-12-13:** see the addendum below.
  - **Qwen4-27B:** re-evaluate it for `coding` when its weights ship.

## Addendum 2026-12-13: `qwen4` slot live (trial)
- **Slot:** `qwen4` in `config/llama-swap.base.yaml`, with the eval flags. It runs on idx2 with 192K
  context and built-in MTP; the engram is mmapped in host RAM.
  - Matrix var `q`, set `q4: (c | x | w) & q & (f | fu)`: it replaces `chat` on idx2, and they evict
    each other like `gemma-26b`.
  - No `ttl`, and no mode overlay touches it. `daily`/`heavy-coding` still warm `chat`, and
    `agentic` warms `gemma-26b`.
  - It's exposed through LiteLLM as `qwen4`, so Open WebUI lists it automatically. `qwen4@high` etc.
    select an effort per request.
- **Effort pin:** `--reasoning-effort low` (b13237 server flag). The template accepts only `xhigh`, `high`
  (its default), `low` and `off`; `medium` raises "Unexpected reasoning effort" (HTTP 500).
- **Thinking off:** the template raises "Conflicting thinking settings" if `enable_thinking=false`
  arrives with any effort other than `off`, and the pinned `low` counts.
  - `docker/litellm/custom_hooks.py` therefore adds `reasoning_effort: "none"` whenever
    `enable_thinking` is false (Open WebUI `### Task:` calls or the caller). llama-server then drops
    the pinned effort.
  - Clients that call llama-swap `:9090` directly must send `reasoning_effort: "none"` instead of
    the kwarg.
  - Regression check on `chat`, `coding` and `small` via LiteLLM: default, kwarg off, task marker and
    `@low` all OK, with no reasoning on the off paths.
- **Live checks (2026-12-13):**
  - default `low`, `@high`/`@xhigh`/`@none`, thinking off (kwarg and task marker) and vision via a
    localhost `image_url` all OK via `:9090` and `:4000`;
  - tool suite 30/30 (mean 1.0 s);
  - with `coding` + `small` co-resident: idx2 30.8 GB, idx1 31.4 GB.
- **Integration:**
  - `comfyui-open`/`comfyui-qwen` (idx1) keep `qwen4` loaded on generate (PR #99 branch).
  - `comfyui-secure` (idx2) unloads it and warms `chat` back afterwards.
  - Added to `scripts/copilot-byok.sh` (prompt 147456 + output 32768, efforts none/high/xhigh,
    vision) and to the aichat example.
- **Still to do:** run it in real chats; then decide whether to swap it in as `chat` and re-fit the
  `heavy-coding`/`agentic` pools.

## Addendum 2026-12-13: Q8_0 engram adopted
- **Change:** the `qwen4` slot loads the Q8_0 engram (21.8 GB, host RAM) with
  `--ple .../engram/Qwen4-35B-A3B-engram-Q8_0.gguf_file` instead of the bundled IQ4_NL table.
  - The bundled `-00002` shard is skipped, not deleted, so dropping `--ple` rolls back.
- **Why:** against the lossless BF16 engram on the same weights, mean KLD falls from 0.0180 to 0.0120
  (−33%). The 99th-percentile KLD falls from 0.192 to 0.122, and top-token agreement rises from 94.5%
  to 95.7%.
  - Perplexity is a tie.
  - A control run of A against A gave KLD 0, so the difference is real. Some of the remaining 0.012
    may be a precision-path floor rather than table error.
- **Cost:** same VRAM (30.9 GB), same prefill and decode (ABBA), same 8 s load. Server RSS goes from
  8.4 to 16 GB (mmap page cache).
- **Checks:** tool suite on the production slot 30/30; vision OK.
- **Not adopted:** the BF16 engram (41 GB RAM). Unsloth found no gain over Q8_0.
- **Data:** `docs/data/qwen4-engram-q8-20261213/`.

## Addendum 2026-12-13: promoted to `chat`, Qwen3.6-35B-A3B retired
- **Decision (owner):** retire Qwen3.6-35B-A3B and make Qwen4 the `chat` slot with default effort
  `low`, plus a `qwen4-high` model at effort `high`.
- **llama-swap:** the `qwen4` block now *is* `chat` (same flags: 192K, MTP, Q8_0 engram via `--ple`,
  `--reasoning-effort low`). `qwen4` stays as a llama-swap alias for direct callers. Matrix var `q`
  and set `q4` are gone; `chat` keeps var `h`, so every existing set and mode is unchanged.
- **LiteLLM:** the `qwen4` entry is replaced by the virtual model `qwen4-high`: a `chat` deployment
  whose effort `high` comes from `_EFFORT_ALIASES` in `custom_hooks.py`.
  - It is only a default. `qwen4-high@<effort>` or the passthrough header still win, and thinking-off
    requests (Open WebUI tasks, `enable_thinking: false`) send `none` instead of failing with HTTP 500.
  - Verified through llama-swap's request capture (`/api/captures/<id>`): `qwen4-high` forwards
    `"reasoning_effort":"high"` and plain `chat` forwards none (server pin low). The template renders
    "Reasoning effort is set to high." Task and kwarg-off calls on both names return no reasoning.
- **heavy-coding:** the `chat` pool (P=4, 131072 ctx = 32k/slot, MTP off) is unchanged. Fit test with
  all four slots filled with ~29k-token prompts at once: peak 26.5 of 32 GB on idx2. MTP-vs-none
  for the pool was not re-measured on b13237. `agentic` swaps `gemma-26b` in on idx2 as before.
- **Clients:** `copilot-byok.sh` (`chat` budget 147456+32768, efforts `none high xhigh`, default low),
  OpenClaw (seed + live, contextWindow 196608, hot-reloaded), pi `models.json`, the aichat example,
  plan-build MCP labels and the Hermes scout skill.
- **Weights:** `models/qwen3.6-35b-a3b-mtp/` (29 GB) moved to `models/cold/qwen3.6-35b-a3b-mtp/`.
  `chat-uncensored-q6` (a separate Qwen3.6 file) stays.
- **Rollback:** move the directory back, restore the previous `chat` block from git (commit `ad749a3`
  has it), re-render with `llama-swap-mode.py set daily`, and drop `qwen4-high` from LiteLLM.

## Alternatives considered
- **Q8_0:** the 38.2 GB main shard doesn't fit one V100. Dual-V100 would take `coding`'s card, and it
  wasn't tested.
- **Replace `coding` now:** it's faster with equal scores, but the evidence is short single-turn tasks.
  Wait for the trial and Qwen4-27B.
- **Do nothing:** `chat` works, but Qwen4 gives 2× prefill and 2× context for free on the same card.

Data and harness: `docs/data/qwen4-35b-a3b-20261213/`, GSM8K in `docs/data/lm-eval/qwen4-gsm8k-20261213/`,
code-eval outputs `evals/*/outputs/qwen4-*`. The tool suite is `scripts/flash-eval/toolcall-strata.py`
pointed at `:8095`. Write-up: [benchmarking.md](../benchmarking.md#qwen4-35b-a3b-vs-chat-coding-and-flash-2026-12-13).

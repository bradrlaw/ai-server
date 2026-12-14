# ADR-0043: Update llama.cpp from b11819 to b13237

- **Status:** Accepted (deployed 2026-12-13)
- **Date:** 2026-12-13
- **Deciders:** @bradrlaw (+ Copilot CLI)
- **Related:**
  - [ADR-0030](0030-llama-cpp-b11819-update.md): the previous update. Same A/B process, superseded as
    the current build.
  - [ADR-0042](0042-qwen4-35b-a3b-evaluation.md): Qwen4 needs this build.
  - [ADR-0014](0014-p100-fast-fp16-carveout.md): the carveout is still applied.

## Context
Production llama.cpp was **b11819** (`0693dbfb9`, 2026-10-22). b11819 cannot load Qwen4-35B-A3B
(`unknown pre-tokenizer type: 'qwen4'`), and it lacks upstream's Qwen4 fixes. ADR-0042 recommends a
`chat` trial of Qwen4, so the owner asked how a full upgrade would affect the existing slots.

The candidate was **b13237** (`e985837fb`, 2026-12-13, 1,418 commits ahead). This is the exact
commit the Qwen4 evaluation used.

## Method
Same process as ADR-0030.

**Builds**
- B was built in the separate clone `src/llama.cpp-qwen4`, with the carveout patch applied and the
  production archs `52;60;61;70`.
- A was the live `build/`.

**Benchmark window** (09:50–11:00Z)
- The daily trio was unloaded.
- Every slot ran its exact `config/llama-swap.base.yaml` flags, and only the binary changed.
- Runs went in ABBA order.
- Tests:
  - `llama-bench`;
  - `mtp-bench.py` (end-to-end, code and summary prompts, with and without MTP);
  - ctx-fit at the production context;
  - KLD/PPL against A's logits on wikitext-2 (8×2048);
  - a `coder-next` A/B.

**Flag check**
- Every flag the slots use still exists.
- The only removed flag is `--defrag-thold`, which is unused.

Data, scripts and the summary are in `docs/data/llamacpp-b13237-ab-20261213/`. Tables are in
[benchmarking.md](../benchmarking.md#llamacpp-update-b11819-to-b13237--ab-and-live-checks-2026-12-13).

## Results

| Slot | Decode | Prefill | VRAM at production ctx | KLD (same top-1) |
|---|---|---|---|---|
| `chat` (Qwen3.6-35B-A3B, GDN MoE) | **+10–17%** (MTP 128→144 t/s) | **2.5–2.9×** | −366 MiB | 2.7e-3 (98.1%), the MoE noise floor |
| `coding` (Qwen3.8-27B Q6_K) | +4–6% (MTP 64→67 t/s) | +6–10% with MTP; −3 to −6% without, at short prompts | −386 MiB | 1.9e-4 (99.84%) |
| `big` (Q8_K_XL, 2× V100) | +3–4% | −9% to +11% | −252 MiB | 1.0e-5 (99.99%) |
| `coder-next` (Qwen3-Next, 2× V100) | +5% | **3.5–4.6×** | about −250 MiB | not run |
| `small` (Gemma-4-12B, Titan X) | ±2% (noise) | ±1% | n/a | 9.0e-4 (99.44%)* |

\* For `small`, ln(PPL B/A) reads +0.32 because the base PPL recomputed from the stored logits is 463,
while A measured itself at 634. B's own PPL is 635, so the artifact is in how the KLD tool stores
Gemma's 262K-entry vocab, not in the build.

The big prefill gains are on the two Gated DeltaNet hybrids (`chat`, `coder-next`). That points at the
CUDA GDN changes in the range: [#31669](https://github.com/ggml-org/llama.cpp/pull/31669) (replay
instead of rollback) and [#33868](https://github.com/ggml-org/llama.cpp/pull/33868) (fused conv-state
and prologue). I did not bisect.

**Live checks after the swap** (`daily` mode, real slot flags):
- **Smoke tests:** all three daily slots ready in 23 s. LiteLLM `:4000` answered correctly on all
  three, streaming and plain.
- **Tool-call suite:**
  - `coding` and `chat`: 30/30.
  - `small`: 28/30 (`repo_grep` picks `run_shell`, as on both earlier builds).
  - `big`: 30/30.
  - `coder-next`: 29/30 (the same `no_tool_2` miss as on b11819).
- **30-minute soak** (248 requests, 0 failures):
  - Decode vs the October soak: `chat` 133→150 (code), `coding` 49→57 (code), `small` unchanged.
  - Needles found at 32K (`chat`) and 117K (`coding`, prefill 565 vs 433 t/s).
  - VRAM was flat. No CUDA error or assert.
  - `chat`'s "truncated" rows are its thinking exceeding the soak's token caps, as in October.
- **On-demand slots:** `big` decodes 45.7 t/s and found a 62K needle (prefill 748 t/s, October 637).
  `coder-next` decodes 84.5 t/s and found a 61K needle (prefill 2,187 t/s, October 340).

## Decision
**Promote b13237 as a drop-in, with no flag changes.** Deployed 2026-12-13 11:17Z:
- fast-forwarded `src/llama.cpp` to `e985837fb`;
- ran `scripts/build-llama.sh`, which re-applies the carveout and checks SASS for sm_52/60/61/70.

Rollback copies:
- `build.prev-0693dbfb9-20261213T111721Z`: pruned on the next build.
- **`build.b11819-golden`**: a new hand-made copy, never pruned.
- `build.b9850-golden`: kept.

## Consequences
- **Positive:**
  - Every V100 slot is faster, and the two GDN hybrids prefill about 3–4× faster.
  - VRAM is 250–390 MiB lower at production contexts.
  - Quality is unchanged.
  - Qwen4 can now run on the production binary (ADR-0042 step 1 done).
- **Negative / trade-offs:**
  - `coding` and `big` prefill without MTP is 3–9% slower on very short prompts; it's faster at 5K+.
  - New default: **`--media-allow-private-urls` is off**, so `image_url`s that point at localhost or
    private addresses are refused. Inline base64 images (what Open WebUI sends) are unaffected.
    *Re-enabled the same day; see the addendum below.*
  - New experimental server tools, MCP and proxy features all default to off. We enable none.
- **Follow-ups:**
  - Rollback, if needed: `cd /srv/ai/src/llama.cpp && mv build build.bad && cp -a build.b11819-golden build`,
    then `/unload` + `llama-swap-mode.py set daily`.
  - Watch the first days of real traffic, as with ADR-0030.

## Alternatives considered
- **Qwen4-only binary** (point just a Qwen4 slot at the side clone): lower risk, but it leaves the
  `chat`/`coder-next` prefill gains on the table. The A/B showed no regression worth avoiding.
- **Latest upstream instead of `e985837fb`:** rejected because only `e985837fb` was A/B'd and used in
  the Qwen4 evaluation.

## Addendum 2026-12-13: private media URLs re-enabled
- The owner wants `image_url` links to localhost and LAN hosts to work (b11819 never checked them),
  so `--media-allow-private-urls` is now in the `common` macro of `config/llama-swap.base.yaml`
  and applies to every llama.cpp slot.
- **Trade-off (SSRF):** anyone who can reach LiteLLM `:4000` with a key, or llama-swap on loopback,
  can make the server send GET requests to internal addresses. It's blind: a non-image reply
  only produces a decode error. Acceptable because only the owner's family hold keys.
  Remove the flag if keys are ever shared more widely.
- Verified live after `set daily`: `chat`, `small` and `coding` all described a test PNG served at
  `127.0.0.1` and at the host's LAN address, via both `:9090` and LiteLLM `:4000` (12/12; HTTP 400
  "host is not a public address" before the change).

## Addendum 2026-12-14: forced `tool_choice` can loop on `chat`
- **Change:** b13237 honours a named `tool_choice` (`{"type":"function","function":{"name":...}}`);
  b11819 ignored it and fell back to `auto` (ADR-0030). It is parsed into the same mode as
  `"required"`, limited to that tool (`common/chat.cpp:340-384`).
- **Mechanism:** in that mode the tool-call grammar is strict, not lazy
  (`common/chat-auto-parser-generator.cpp:85-90, 363-369`): optional text, then a mandatory tool call.
  End-of-generation is not allowed before the call. If the model starts answering in prose, it can't
  stop, so it repeats itself until `max_tokens`.
- **Measured** (prompt "Double the number 21.", `max_tokens` 4096, 20 runs each):

  | Slot | Named tool | `"required"` | No `tool_choice` |
  |---|---|---|---|
  | `chat` (Qwen4) | 16 calls, 4 loops | 14 calls, 6 loops | 0 loops (5 calls, 15 text answers) |
  | `coding` | 19 calls, 1 loop | 20 calls | not run |

  The loop is "**Answer: 42** Want me to do anything else…" repeated, with almost no reasoning.
  Sampling doesn't fix it: the model-card thinking settings gave 2/20 loops, `presence_penalty` 1.5
  gave 6/20. This is the `forced_choice` miss in the suite (`chat` 42/45 in the ADR-0045 pool test).
- **Impact:** only callers that force a tool, for example LangChain `with_structured_output` in
  function-calling mode, Instructor's tools mode, or an OpenClaw request asking for a required tool.
  With no `max_tokens` the reply can run until the 196K context fills, holding `chat`'s single daily
  slot for a long time. That duration is an estimate; I didn't run it.
- **Current clients don't force tools:**
  - Copilot CLI BYOK 1.0.114: a live session captured at llama-swap sent no `tool_choice` and
    `max_tokens` 32768.
  - Open WebUI only forwards `tool_choice` when an API caller supplies it, in both tool modes.
  - The repo's scripts don't set it.
- **Decision (owner, 2026-12-14):** document only; no LiteLLM hook. Options if a client ever needs
  forced tools on `chat`:
  - cap `max_tokens` on forced requests in `custom_hooks.py`;
  - downgrade forced to `auto` (the model then often answers in text);
  - send those requests to `coding`.

# Concurrency & throughput benchmarking

How to measure how the server behaves under concurrent load — the "tokens/sec vs
concurrent users" curve popularised by Alex Ziskind's local-LLM videos.

> **GPU 0 changed on 2026-07-27.** Sections dated before then ran GPU 0 (idx0) on a Tesla
> P100-16GB, including the `fast` rows of the July sweeps and the P100 sections below. That card
> died ([ADR-0017](adr/0017-p100-hbm-ecc-death-titan-x-stopgap.md)), so those idx0 numbers are
> historical. idx0 is now a 12 GB GTX Titan X stopgap serving `small` (dense Gemma-4-12B, no MTP
> draft); `fast` was renamed `small` on 2026-08-24.

## Contents

- [Tooling](#tooling)
- [Quick start — Ziskind's harness against LiteLLM](#quick-start--ziskinds-harness-against-litellm)
- [The critical caveat: `--parallel N` caps concurrency](#the-critical-caveat---parallel-n-caps-concurrency)
- [Baseline results (2026-07-21)](#baseline-results-2026-07-21)
- [`--parallel` throughput sweep (2026-08-24)](#--parallel-throughput-sweep-2026-08-24)
- [`--parallel` throughput sweep (2026-07-21)](#--parallel-throughput-sweep-2026-07-21)
  - [The catch: `--parallel N` divides per-request context](#the-catch---parallel-n-divides-per-request-context)
- [MoE on the P100 (16 GB) — Gemma-4-26B-A4B (2026-07-22)](#moe-on-the-p100-16-gb--gemma-4-26b-a4b-2026-07-22)
  - [Context ceiling + parallel scaling at large context (2026-07-22)](#context-ceiling--parallel-scaling-at-large-context-2026-07-22)
- [ComfyUI image generation — P100 vs V100 (txt2img, 2026-07-22)](#comfyui-image-generation--p100-vs-v100-txt2img-2026-07-22)
- [P100 `fast` slot: 12B dense vs 26B-A4B MoE — TTFT & prefill (2026-07-22)](#p100-fast-slot-12b-dense-vs-26b-a4b-moe--ttft--prefill-2026-07-22)
- [MTP speculative decode on our `chat` model — Qwen3.6-35B-A3B (2026-07-23)](#mtp-speculative-decode-on-our-chat-model--qwen36-35b-a3b-2026-07-23)
  - [MTP on the `coding` model — Qwen3.6-27B Q6_K (2026-07-23)](#mtp-on-the-coding-model--qwen36-27b-q6_k-2026-07-23)
  - [Chaining `ngram-mod` before `draft-mtp` on the `coding` slot (2026-07-25)](#chaining-ngram-mod-before-draft-mtp-on-the-coding-slot-2026-07-25)
  - [MTP draft-depth sweep on `coding` — shipping `n_max` 2→3 (2026-07-25)](#mtp-draft-depth-sweep-on-coding--shipping-n_max-23-2026-07-25)
  - [MTP on the uncensored `chat-uncensored-q6` model — Qwen3.6-35B-A3B heretic (2026-07-23)](#mtp-on-the-uncensored-chat-uncensored-q6-model--qwen36-35b-a3b-heretic-2026-07-23)
  - [MTP on the `gemma-31b` model — Gemma-4-31B dense, separate draft head (2026-07-23)](#mtp-on-the-gemma-31b-model--gemma-4-31b-dense-separate-draft-head-2026-07-23)
  - [MTP benefit by prompt type & temperature — is "MTP hurts creative writing" a Metal artefact? (2026-07-24)](#mtp-benefit-by-prompt-type--temperature--is-mtp-hurts-creative-writing-a-metal-artefact-2026-07-24)
- [Output-quality benchmark — GSM8K across the served roster (2026-07-24)](#output-quality-benchmark--gsm8k-across-the-served-roster-2026-07-24)
- [Candidate eval — Ternary-Bonsai-27B (ternary Q2_0) on the P100 (2026-07-26)](#candidate-eval--ternary-bonsai-27b-ternary-q2_0-on-the-p100-2026-07-26)
- [Candidate eval — ThinkingCap-Qwen3.6-27B (token-efficient fine-tune) vs the `coding` base (2026-07-26)](#candidate-eval--thinkingcap-qwen36-27b-token-efficient-fine-tune-vs-the-coding-base-2026-07-26)
- [ComfyUI V100 power-cap sweep — does generation benefit from more watts? (2026-08-04)](#comfyui-v100-power-cap-sweep--does-generation-benefit-from-more-watts-2026-08-04)
- [MiniMax-H3 video — native fp16 on V100 (`--fp16-unet` + overflow fix, 2026-08-27)](#minimax-h3-video--native-fp16-on-v100---fp16-unet--overflow-fix-2026-08-27)
- [Qwen-Image-Edit — native fp16 on V100 (`--fp16-unet` + overflow fix, 2026-12-14)](#qwen-image-edit--native-fp16-on-v100---fp16-unet--overflow-fix-2026-12-14)
- [Qwen3.8-27B migration — `coding` + `big` benchmark suite (2026-08-15)](#qwen38-27b-migration--coding--big-benchmark-suite-2026-08-15)
  - [Single-stream throughput (llama-bench, raw — no MTP), pp512 / tg128 t/s](#single-stream-throughput-llama-bench-raw--no-mtp-pp512--tg128-ts)
  - [MTP self-speculative decode (echo-heavy `code` prompt)](#mtp-self-speculative-decode-echo-heavy-code-prompt)
  - [GSM8K quality (5-shot, greedy, n=100)](#gsm8k-quality-5-shot-greedy-n100)
  - [`reasoning_effort` — the `xhigh` default is pathological for codegen](#reasoning_effort--the-xhigh-default-is-pathological-for-codegen)
  - [Code-generation evals (`scripts/eval-run.py`, objective `check.py` score)](#code-generation-evals-scriptseval-runpy-objective-checkpy-score)
  - [`big` slot: UD-Q6_K_XL vs UD-Q8_K_XL A/B (2026-08-15)](#big-slot-ud-q6_k_xl-vs-ud-q8_k_xl-ab-2026-08-15)
- [Single-stream engine benchmarks (`llama-bench`, 2026-07-01/02)](#single-stream-engine-benchmarks-llama-bench-2026-07-0102)
  - [Coding-model benchmark — Qwen3.6-27B on the V100s (2026-07-01)](#coding-model-benchmark--qwen36-27b-on-the-v100s-2026-07-01)
  - [MoE benchmark — Qwen3.6-35B-A3B on the V100s (2026-07-01)](#moe-benchmark--qwen36-35b-a3b-on-the-v100s-2026-07-01)
  - [Uncensored fine-tune smoke test — Qwen3.6-35B-A3B-Uncensored (HauhauCS-Aggressive, 2026-07-01)](#uncensored-fine-tune-smoke-test--qwen36-35b-a3b-uncensored-hauhaucs-aggressive-2026-07-01)
  - [Tensor-parallel / multi-GPU reality (measured 2026-07-01)](#tensor-parallel--multi-gpu-reality-measured-2026-07-01)
  - [coding context-window sweep (2026-07-02)](#coding-context-window-sweep-2026-07-02)
  - [Prompt-processing (prefill) tuning — `--ubatch-size` (2026-07-02)](#prompt-processing-prefill-tuning----ubatch-size-2026-07-02)
  - [Gemma-4 benchmarks + context/ubatch tuning (2026-07-02)](#gemma-4-benchmarks--contextubatch-tuning-2026-07-02)
- [llama.cpp update b9850 to b11819 — A/B on the V100s (2026-10-22)](#llamacpp-update-b9850-to-b11819--ab-on-the-v100s-2026-10-22)
- [Host memory bandwidth — STREAM on the i7-6950X (2026-09-23)](#host-memory-bandwidth--stream-on-the-i7-6950x-2026-09-23)

## Tooling

| Tool | Layer | What it measures | Use it for |
|------|-------|------------------|-----------|
| [`llm-scaling-bench`](https://github.com/alexziskind1/llm-scaling-bench) (Ziskind) | HTTP / OpenAI API | Aggregate tokens/sec, req/sec, success rate as concurrency sweeps | End-to-end client experience through LiteLLM (matches Ziskind's methodology) |
| `llama-batched-bench` (ships with llama.cpp, in `src/llama.cpp/build/bin`) | engine | Prompt/gen throughput across N parallel sequences, no HTTP | Clean per-model/per-GPU slot-scaling numbers |
| `llama-bench` (llama.cpp) | engine | **Single-stream** prompt/gen speed only — *not* concurrency | Raw per-GPU baseline |
| [HF `inference-benchmarker`](https://github.com/huggingface/inference-benchmarker), NVIDIA GenAI-Perf, llmperf | HTTP / OpenAI API | TTFT, inter-token latency, throughput | Deeper latency metrics / engine comparisons |

`llama-bench` does **not** exercise concurrency (it's single-stream); use
`llm-scaling-bench` (whole stack) or `llama-batched-bench` (engine only) for that.

## Quick start — Ziskind's harness against LiteLLM

```sh
# Default: model=coding, users [1,2,4,8,16], via LiteLLM :4000 (key from docker/.env)
scripts/bench-concurrency.sh

# Other models / sweeps:
BENCH_MODEL=chat scripts/bench-concurrency.sh
BENCH_USERS="1,2,4,8,16,32" BENCH_MODEL=fast scripts/bench-concurrency.sh

# Bypass LiteLLM and hit the llama-swap router directly:
BENCH_API_URL=http://127.0.0.1:9090/v1/chat/completions scripts/bench-concurrency.sh
```

The script clones the harness into `benchmarks/` (gitignored), bootstraps a venv
(python3-venv/ensurepip is absent, so it fetches `get-pip.py`), writes an
env-driven `bench_aiserver.py` (no hardcoded secrets), sets the sweep, and runs.
Results land in `benchmarks/llm-scaling-bench/results/*.csv`; render charts with
`.venv/bin/python scripts/plot_results.py --latest` (HTML works; PNG needs Chrome
for Kaleido).

Env vars: `BENCH_MODEL`, `BENCH_USERS` (comma list), `BENCH_MAX_TOKENS`,
`BENCH_API_URL`, `BENCH_API_KEY`.

## The critical caveat: `--parallel N` caps concurrency

Each model's concurrency is bounded by `--parallel N` in its `config/llama-swap.base.yaml` block
(or the active mode overlay in `config/modes/`; the router reads the generated, gitignored
`config/llama-swap.yaml`).
Most daily models run `--parallel 1`, so **concurrent requests serialise**:
aggregate tokens/sec stays flat and the stack returns `429 Too many requests` once
the single slot's queue overflows. `coder-next` is `--parallel 2` (two 131k slots).

To measure *real* engine concurrency, raise `--parallel` on the model block (KV
cache grows ~linearly per slot — watch VRAM with `nvidia-smi`) and re-run.

## Baseline results (2026-07-21)

`coding` (Qwen3.6-27B Q6_K, V100 idx1, `--parallel 1`), 512 max tokens, via LiteLLM:

| Concurrent users | Total time (s) | Tokens/sec | Success |
|-----------------:|---------------:|-----------:|--------:|
| 1  | 23.3  | 21.9 | 100% |
| 2  | 46.6  | 22.0 | 100% |
| 4  | 93.4  | 21.9 | 100% |
| 8  | 187.1 | 21.9 | 100% |
| 16 | 233.9 | 21.9 | 62.5% (6× `429`) |

`fast` (Gemma-4-12B, P100 idx0, `--parallel 1`), 128 max tokens: flat ~26 tok/s at
1/2/4 users.

**Reading:** total time scales linearly with users while tokens/sec is flat — pure
single-slot serialisation, exactly the behaviour Ziskind reports for stock
llama.cpp/LM Studio. Throughput does **not** improve with concurrency on a
`--parallel 1` model; past the queue depth the gateway/engine sheds load with 429s.

> The `429` is **llama-swap's** per-model `concurrencyLimit` (default **10**),
> *not* the engine — raise it per model in `config/llama-swap.base.yaml` (then re-render with
> `scripts/llama-swap-mode.py set <mode>`) if you want the
> router to admit more simultaneous requests.

## `--parallel` throughput sweep (2026-08-24)

Re-run of the `--parallel` sweep on the **current roster** (Qwen3.8-27B `coding`/`big`,
`small` on the GTX Titan X stopgap that replaced the dead P100), 256 max tokens,
concurrency 1–16. Harness/method unchanged from the 2026-07-21 baseline below
(`scripts/parallel-sweep.py`, benchmarking `:9090` directly, restoring the pristine
`llama-swap.yaml` on exit). Chart labels show slot **and** backing model.

![--parallel throughput sweep (2026-08-24) — out of date, rerun coming soon](img/parallel-sweep-20260824.png?v=2)

*Raw data: [`data/parallel-sweep-20260824.csv`](data/parallel-sweep-20260824.csv)
(regenerate the chart with `benchmarks/llm-scaling-bench/.venv/bin/python
scripts/plot-parallel-sweep.py docs/data/parallel-sweep-20260824.csv -o
docs/img/parallel-sweep-20260824.png --config config/llama-swap.yaml`; the
`--config` flag reads slot→model names from the live router config).*

Peak aggregate tokens/sec per `--parallel`, and VRAM at the best setting:

| Model | GPU / kind | ctx | P=1 | P=2 | P=4 | P=8 | Best | VRAM@best |
|-------|-----------|----:|----:|----:|----:|----:|------|-----------|
| coding      | V100 idx1, Qwen3.8-27B Q6_K **+MTP** | 163840 | **33** | 35 | 36 | OOM | P=4 | 31.7/32 GB |
| chat        | V100 idx2, Qwen3.6-35B-A3B MoE **+MTP** | 98304 | 118 | 120 | 125 | **127** | P=8 | 32.2/32 GB |
| small       | Titan X idx0, Gemma-4-12B (dense) | 32768 | 19 | 32 | **37** | OOM | P=4 | 11.6/12 GB |
| big         | dual-V100, Qwen3.8-27B Q8_K_XL **+MTP** | 262144 | 38 | 48 | 54 | **61** | P=8 | 24.8/32 GB/card |
| coder-next  | dual-V100, Qwen3-Coder-Next MoE | 262144 | 74 | 111 | 145 | **191** | P=8 | 28.5/32 GB/card |
| gemma-31b   | V100 idx1, Gemma-4-31B (dense) **+MTP** | 131072 | 34 | 46 | **70** | OOM | P=4 | 31.2/32 GB |
| gemma-26b   | V100 idx2, Gemma-4-26B-A4B MoE | 131072 | 102 | 177 | 228 | **293** | P=8 | 22.1/32 GB |

Patterns (and what changed vs the 2026-07-21 baseline):
- **MTP self-speculative decode reshapes the curve.** Four slots now run MTP (`coding`, `chat`,
  `big`, `gemma-31b`; the sweep doesn't strip it). MTP **boosts single-user speed** — `coding` P=1
  22→**33** tok/s, `chat` P=1 84→**118**, `big` P=1 23→**38** — but **flattens `--parallel`
  scaling on the single-card Qwen slots**: MTP already spends the batch dimension on draft+verify,
  so extra sequences find little compute headroom.
  `coding` is nearly flat (33→36) and its compute buffers are already ~31.7 GB at P=4,
  so **P=8 OOMs**; `chat`'s ceiling actually *dropped* (P=8 194→127). `big` and `gemma-31b` still
  climb (61 at P=8 and 70 at P=4, vs July's 59 and 67). Net: MTP is a win
  for interactive single-user coding, a wash-to-loss for many-slot throughput. Daily
  keeps these slots at `--parallel 1`, which is the right call.
- **Non-MTP models scale as before.** `gemma-26b` is still the throughput champ
  (**293 tok/s** at P=8) and `coder-next` reaches **191** — both within a few percent of July,
  confirming the harness and the dual-V100 path are stable.
- **VRAM-tight dense models cap early.** `small` (12 GB Titan X) and `gemma-31b`
  (31 GB at P=4) OOM before P=8 — the batch *compute* buffers, not KV, are what grow.
- **`small` is the slowest tier by design** (Titan X Maxwell stopgap): 19 tok/s single
  user, best 37 at P=4. This is the "not actually fast" slot the rename fixed.

The per-request-context tradeoff from the baseline still applies verbatim: raising
`--parallel` divides `--ctx-size` across slots, so the max-throughput setting is not
automatically the right daily setting — see the table under the 2026-07-21 section.

## `--parallel` throughput sweep (2026-07-21)

`scripts/parallel-sweep.py` sweeps `--parallel` per model (editing the active
`llama-swap.yaml` + `concurrencyLimit` from a pristine snapshot, benchmarking
`:9090` directly, restoring on exit), 160 max
tokens, concurrency 1–16. **Raising `--parallel` splits `--ctx-size` across slots,
so KV VRAM stays ~flat** — the GPU batch-decodes N sequences for real aggregate
speedup (the *compute* buffers grow, which is what OOMs the VRAM-tight models).

Peak aggregate tokens/sec per `--parallel`, and VRAM at the best setting:

![--parallel throughput sweep — peak aggregate tok/s per model](img/parallel-sweep-20260721.png)

*Raw data: [`data/parallel-sweep-20260721.csv`](data/parallel-sweep-20260721.csv)
(regenerate the chart with `benchmarks/llm-scaling-bench/.venv/bin/python
scripts/plot-parallel-sweep.py docs/data/parallel-sweep-20260721.csv -o
docs/img/parallel-sweep-20260721.png`).*

| Model | GPU / kind | ctx | P=1 | P=2 | P=4 | P=8 | Best | VRAM@best |
|-------|-----------|----:|----:|----:|----:|----:|------|-----------|
| coding      | V100 idx1, dense 27B    | 204800 | 22 | 37 | 47 | **60**  | P=8 | 30.2/32 GB |
| chat        | V100 idx2, MoE 35B-A3B  | 131072 | 84 | 127 | 156 | **194** | P=8 | 30.5/32 GB |
| fast        | P100 idx0, Gemma 12B    | 131072 | 27 | 49 | **53** | OOM  | P=4 | 13.4/16 GB |
| big         | dual-V100, dense 27B Q6 | 262144 | 23 | 38 | 47 | **59**  | P=8 | ~21/32 GB/card |
| coder-next  | dual-V100, MoE 80B-A3B  | 262144 | 73 | 107 | 139 | **182** | P=8 | ~28.5/32 GB/card |
| gemma-31b   | V100 idx1, dense 31B    | 131072 | 30 | 53 | **67** | OOM  | P=4 | 29.2/32 GB |
| gemma-26b   | V100 idx2, MoE 25B-A4B  | 131072 | 100 | 171 | 221 | **281** | P=8 | ~19/32 GB |

Patterns:
- **Gains are sublinear but big** (~2.6–2.9× at the ceiling): batched decode shares
  GPU compute across sequences.
- **MoE models scale best** (chat, coder-next, gemma-26b) — few active params leave
  compute headroom; `gemma-26b` is the throughput champ at **281 tok/s**.
- **VRAM-tight dense models OOM before P=8**: `fast` (P100 16 GB) and `gemma-31b`
  (already 29 GB at P=4) cap at **P=4**; the batch *compute* buffers, not KV, grow.
- **Dual-card models** (`big`, `coder-next`) have per-card headroom and reach P=8;
  `coder-next`'s DeltaNet keeps KV flat, so it's especially cheap to parallelise.

### The catch: `--parallel N` divides per-request context

`--ctx-size` is the **total** KV, split evenly across slots, so more slots = less
context **per request**:

| Model | ctx | P=2 /slot | P=4 /slot | P=8 /slot |
|-------|----:|----------:|----------:|----------:|
| coding     | 204800 | 102400 | 51200 | 25600 |
| chat       | 131072 |  65536 | 32768 | 16384 |
| big        | 262144 | 131072 | 65536 | 32768 |
| coder-next | 262144 | 131072 | 65536 | 32768 |
| gemma-31b  | 131072 |  65536 | 32768 | 16384 |
| gemma-26b  | 131072 |  65536 | 32768 | 16384 |

So the max-throughput setting is **not** automatically the right daily setting: an
agentic coding client that needs 100k+ context can't use `--parallel 8`
(25 k/slot on `coding`). Pick `--parallel` per model by weighing **multi-user
throughput vs per-request context** for that model's real workload — e.g. single-user
agentic coding wants few slots/large context; multi-user family chat wants many slots.

## MoE on the P100 (16 GB) — Gemma-4-26B-A4B (2026-07-22)

> **Historical:** the P100 died 2026-07-27 (ADR-0017). The 26B MoE (~15.9 GB) doesn't fit the
> 12 GB Titan X stopgap; it returns to `small` when a 16 GB+ card does.

Which MoE model fits on the **Tesla P100-16GB** (idx0, sm_60)? An MoE's *total*
params (all experts) must be resident, so weight size — not active params — sets
the floor. Of the Qwen 3.6 / Gemma 4 roster, only **Gemma-4-26B-A4B** (25B total /
~3.8B active, QAT `UD-Q4_K_XL`, 14 GB file) fits: its weight buffer is **13.6 GB**,
leaving ~2.8 GB for KV + compute. `Qwen3.6-35B-A3B` does **not** fit at any local
quant (smallest is `Q4_K_M`, 20 GB > 16 GB) — it would need a `Q2_K`/`IQ3` (~13–15 GB).
The dense Gemma 4 12B/31B and the huge `Qwen3-Coder-Next` MoE are out of scope here.

Standalone sweep (`scripts/p100-moe-sweep.py`, pins the model to idx0 on a private
port so llama-swap can't re-warm `fast` mid-run; total ctx 8192, `q8_0` KV, 256 max
tokens, concurrency 1–16, restores daily on exit):

| `--parallel` | conc 1 | 2 | 4 | 8 | 12 | 16 | Peak | VRAM@peak |
|----:|----:|----:|----:|----:|----:|----:|----:|----:|
| 1 | 51.9 | 51.7 | 51.6 | 51.7 | 51.6 | 51.6 | **51.9** | 14.3 GB |
| 2 | 52.0 | 86.3 | 86.8 | 86.8 | 86.8 | 85.5 | **86.8** | 14.5 GB |
| 4 | 52.0 | 85.7 | 105.2 | 104.9 | 102.6 | 100.6 | **105.2** | 14.8 GB |
| 8 | 51.7 | 86.4 | 105.6 | 99.3 | 100.5 | 99.1 | **105.6** | 15.0 GB |

*(aggregate tokens/sec; 100 % success at every point.)*

*Raw data: [`data/p100-moe-sweep-gemma26b-20260722.csv`](data/p100-moe-sweep-gemma26b-20260722.csv).*

Findings:
- **Single-stream ~52 tok/s** — snappy for a 25B-class model, thanks to only ~3.8B
  active params (behaves like a small dense model on decode).
- **Best aggregate ~105 tok/s at `--parallel 4` (conc ≥4)**; `--parallel 8` doesn't
  improve on 4 (2 slots per active pass already saturate the P100's compute), so
  **P=4 is the sweet spot** — fewer slots means more context per request too.
- **Never OOMs**: 14.3 → 15.0 GB across P=1→8 (KV is cheap: `q8_0` + few KV heads
  add only ~few-hundred MB even at 32k ctx). The P100 has ~1.4 GB to spare at P=8.
- Context scales cheaply too — verified **32k ctx also fits** (14.6 GB @ P=1).

So the P100 can host a genuinely useful ~105 tok/s multi-user MoE (`gemma-26b`),
not just the 12B `fast` — a viable alternative tenant for the aux card.

### Context ceiling + parallel scaling at large context (2026-07-22)

How big a context fits, and can we still parallelise it? (`gemma-26b`, `q8_0` KV,
standalone on idx0.) Gemma-4's **interleaved sliding-window attention** (5 of every
6 layers are windowed) keeps KV remarkably cheap — ~15.5 MiB per 1k tokens — so a
huge context fits before the 16 GB wall.

**Single-user context ceiling** (`--parallel 1`, total = per-request context):

| total ctx | loads? | VRAM | single-stream tok/s |
|----:|:--:|----:|----:|
| 8 k    | ✅ | 14.3 GB | 52 |
| 64 k   | ✅ | 15.2 GB | 50 |
| **128 k** | ✅ | **16.18 GB** (~0.2 GB free) | 50 |
| 192 k  | ❌ OOM | — | — |
| 256 k (native) | ❌ OOM | — | — |

**128 k is the practical single-user ceiling** — it fills the card, and decode holds
~50 tok/s. 192 k+ OOMs (KV alone would exceed the free budget).

**Parallel scaling at large context** — `--ctx-size` is the *total* KV split across
slots, so `--parallel P` gives `total/P` context **per request**. Aggregate tok/s
at **64 k total**:

| `--parallel` | per-req ctx | VRAM | peak agg tok/s |
|----:|----:|----:|----:|
| 1 | 64 k | 15.2 GB | 50 |
| 2 | 32 k | 15.3 GB | 82 |
| 4 | 16 k | 15.6 GB | **100** |
| 8 |  8 k | 16.2 GB | 97 |

At **64 k total the model still scales to ~100 tok/s at `--parallel 4`** (16 k/slot)
and even P=8 fits (16.2 GB). But at **128 k total only `--parallel 1` fits** — P≥2
OOMs (no VRAM left for a second slot's compute buffers).

**The tradeoff (VRAM-bound):** on the P100 `gemma-26b` can do *either* ~128 k
single-user context *or* ~100 tok/s multi-user throughput (64 k total, 16 k/slot) —
not both. Pick per workload: one long-context agent → `--parallel 1 --ctx 131072`;
a few concurrent chat users → `--parallel 4 --ctx 65536`.

*Raw data: [`data/p100-moe-ctx-sweep-gemma26b-20260722.csv`](data/p100-moe-ctx-sweep-gemma26b-20260722.csv).*



## ComfyUI image generation — P100 vs V100 (txt2img, 2026-07-22)

> **Historical:** the P100 died 2026-07-27 (ADR-0017). All three ComfyUI instances run on the
> V100s.

How much does the aux **P100 (sm_60)** lose to a **V100 (sm_70)** on diffusion
image generation? Unlike LLM decode (memory-bandwidth bound, where the P100's HBM2
keeps it within ~1.5× of a V100), image sampling is **fp16-compute bound** — and the
V100 has Volta **fp16 tensor cores** while the P100 has none. That gap shows.

Method: two *dedicated* temporary ComfyUI instances from the shared venv/checkpoints,
one pinned to the P100 (idx0), one to a V100 (idx1), each with its own port + temp/
output/user dirs + sqlite db; all llama-swap models unloaded (and kept unloaded) so
each card is clean. Identical core-node txt2img graph (euler/normal, cfg 7, 30 steps),
one discarded priming run then 3 timed runs. Driver:
[`scripts/comfyui-gpu-bench.py`](../scripts/comfyui-gpu-bench.py).

| Workflow | GPU | cold (load) | warm avg | sampler | VRAM | speedup |
|---|---|---:|---:|---:|---:|---:|
| **SD 1.5** 512×512, 30 steps | P100 | 10.3 s | 8.72 s | 3.7 it/s | 3.2 GB | — |
| (DreamShaper_8, fp16)        | V100 |  3.7 s | **2.23 s** | **17.0 it/s** | 3.8 GB | **3.9× / 4.6× it/s** |
| **SDXL** 1024×1024, 30 steps | P100 | 69.6 s | 78.7 s | 0.38 it/s | 5.6 GB | — |
| (sd_xl_base_1.0, fp16)       | V100 | 13.8 s | **10.6 s** | **3.22 it/s** | 7.5 GB | **7.4× / 8.5× it/s** |

**Takeaways:**
- The V100 is **~4× faster on SD 1.5 and ~7–8× faster on SDXL** — a *much* wider gap
  than the ~1.5× we see on LLM decode. Image sampling saturates fp16 matmul, which is
  exactly where Volta tensor cores (V100) beat the tensor-core-less P100 (Pascal).
- The gap **widens with resolution/model size**: SDXL's larger UNet is more
  compute-bound, so the P100 falls further behind (0.38 it/s → ~2.6 s per step).
- Both models fit the P100 comfortably (SDXL peak only 5.6 GB — no fp8 needed at
  fp16; recall sm_60/70 have no fp8 anyway). **The P100 is a fine *offload* card for
  batch/low-priority image jobs, but keep interactive ComfyUI on a V100.**

*Raw data: [`data/comfyui-p100-v100-txt2img-20260722.csv`](data/comfyui-p100-v100-txt2img-20260722.csv).*



## P100 `fast` slot: 12B dense vs 26B-A4B MoE — TTFT & prefill (2026-07-22)

> **Historical:** the P100 died 2026-07-27 (ADR-0017). `fast` is now `small`, and on the 12 GB
> Titan X stopgap it is the dense 12B, the only one of the two that fits.

Should the always-on P100 `fast` slot serve the dense **Gemma-4-12B** or the
**Gemma-4-26B-A4B MoE** (25B total / ~3.8B active)? Focus: time-to-first-token
(TTFT) and prompt-processing (prefill) speed. Both pinned to the P100 (idx0),
flash-attn on, ub2048, greedy; TTFT measured client-side over a streamed
`/completion`, prefill/decode from the server's own `timings`. Driver:
[`scripts/p100-ttft-fast-vs-moe.py`](../scripts/p100-ttft-fast-vs-moe.py).

| Prompt | TTFT (12B → MoE) | Prefill tok/s (12B → MoE) | Decode tok/s (12B → MoE) |
|---|---|---|---|
| 123 tok  | 1.02 s → **0.62 s** | 121 → **200** | 30.0 → **61.3** |
| 501 tok  | 2.12 s → **1.41 s** | 247 → **372** | 29.8 → **63.7** |
| 2 040 tok | 7.14 s → **3.61 s** | 286 → **568** | 27.4 → **60.5** |
| 6 144 tok | 23.25 s → **11.38 s** | 265 → **542** | 28.0 → **58.9** |
| VRAM | ~8.5 GB | | ~15.3 GB |

**The MoE wins every latency metric** — it fires only ~3.8B params/token, so both
prefill and decode are cheaper *despite* 25B total weights:
- **TTFT 1.6–2× faster** (gap widens with prompt length — matters for RAG/long ctx).
- **Prefill 1.5–2× faster** (568 vs 286 tok/s at 2k).
- **Decode ~2× faster** (~60 vs ~29 tok/s), plus higher quality (25B knowledge).

**The one cost is VRAM headroom.** The MoE keeps all experts resident (~15.3 GB of
16 GB) vs the 12B's ~8.5 GB, so it's VRAM-bound on the P100 — it can't do both large
ctx *and* high parallelism (measured fit envelope: ctx 32768 ub1024 P=1 → 1.2 GB
free; ctx 24576 P=2 → 1.0 GB free; **P=4 or 48k+ ctx OOMs**).

**Decision (2026-07-22): swapped `fast` → the MoE.** Deployed daily as ctx **32768**,
ub1024, `--parallel 1`, `--reasoning-budget 0` (~15.3 GB). The parallel overlays cap
`fast` at **P=2 / ctx 24576** (agentic, heavy-coding). The dense 12B stays available
as **`fast-12b`** (128k ctx, ~8.5 GB) for when you need max single-user context or
P100 headroom (e.g. a co-resident image-gen offload job).

*Raw data: [`data/p100-ttft-fast-vs-moe-20260722.csv`](data/p100-ttft-fast-vs-moe-20260722.csv).*



## Single-stream engine benchmarks (`llama-bench`, 2026-07-01/02)

These are the **single-stream** per-model / per-GPU numbers gathered during
bring-up with `llama-bench` (prefill `pp` and token-gen `tg`), plus the
context-window and `--ubatch-size` tuning that set the current `config/llama-swap`
args. They measure raw engine speed for one request — for concurrency see the
`--parallel` sweep above. (Moved here from `server-setup.md`.)

### Coding-model benchmark — Qwen3.6-27B on the V100s (2026-07-01)
Model: `Qwen3.6-27B` (dense, hybrid linear+full attention, `qwen35` arch — see
ADR-0008). GGUFs from `unsloth/Qwen3.6-27B-GGUF` in `/srv/ai/models/qwen3.6-27b/`.
Bench: `scripts/bench-qwen3.6-27b.sh` (llama-bench, -p512 -n128 -r3, depths 0/8192).
Raw: `/srv/ai/models/qwen3.6-27b/bench-*/results.md`.

**tg128 = token-gen t/s (interactive speed); pp512 = prompt-processing t/s.**

| Quant / config          | pp512 | tg128 | pp @8k | tg @8k |
|-------------------------|------:|------:|-------:|-------:|
| Q6_K  single V100       |  870  | 25.6  |  748   | 22.7   |
| Q6_K  dual — layer      |  873  | 25.6  |  754   | 24.6   |
| Q6_K  dual — row        |  203  | 21.4  |  195   | 20.4   |
| BF16  dual — layer      |  183  | 12.1  |  163   |  9.6   |
| BF16  dual — row        |  193  | 12.2  |  162   |  9.7   |

**Findings (answers the ADR-0005 TP question):**
- **Splitting a model that fits one card gives ~no throughput benefit.** Q6_K
  single vs dual-layer is a tie (~25.6 tg). Dual's value is *capacity*, not speed.
- **`-sm row` is bad on this box:** ~4× slower prompt processing (203 vs 872 pp)
  from per-layer PCIe sync (no NVLink). **Use `-sm layer` (default), never `row`.**
- **BF16 needs both cards and runs ~2× slower than Q6_K** (12 vs 25.6 tg) for a
  marginal quality gain → not worth it for serving.
- **Dual-layer helps slightly at depth** (24.6 vs 22.7 tg @8k): KV cache spread
  over 2 cards eases the memory-bandwidth hit as context grows.

**Serving recommendation:** run **Q6_K on a single V100** (`-sm none`,
`CUDA_VISIBLE_DEVICES=1`), leaving V100 #2 free for a second model (e.g. the
35B-A3B MoE or a 2nd instance). Only tensor-split (layer) when a model/context
genuinely won't fit on one card.

### MoE benchmark — Qwen3.6-35B-A3B on the V100s (2026-07-01)
Model: `Qwen3.6-35B-A3B` (MoE, 34.66B total / ~3B active, `qwen35moe` arch).
GGUF `unsloth/...UD-Q6_K` in `/srv/ai/models/qwen3.6-35b-a3b/`.
Bench: `scripts/bench-qwen3.6-35b-a3b.sh`. Raw: `.../bench-*/results.md`.

| Quant / config          | pp512 | tg128 | pp @8k | tg @8k |
|-------------------------|------:|------:|-------:|-------:|
| Q6_K  single V100       |  773  | 97.6  |  697   | 95.2   |
| Q6_K  dual — layer      |  755  | 97.1  |  704   | 95.0   |
| Q6_K  dual — row        |  467  | 42.1  |  438   | 41.4   |
| BF16  dual (layer/row)  |  — DID NOT FIT (weights ~69 GB > 64 GB VRAM) — |

**Findings:**
- **MoE is ~3.8× faster than the dense 27B** (97.6 vs 25.6 tg t/s) — only ~3B of
  35B params active per token. Big win for latency/interactive use.
- Single vs dual-layer = tie again (~97 tg): confirms splitting a model that fits
  one card yields no throughput gain (dual = capacity, not speed).
- **`-sm row` is even worse for MoE**: tg halves (42 vs 97) — expert routing +
  per-layer PCIe sync. Never use row on this box.
- **BF16 MoE won't run**: 69 GB weights > 64 GB (2×V100). Q6_K (27 GB) fits ONE
  card and is the practical max-quality config; Q8_0 (37 GB) would need both cards
  if higher precision is ever wanted.

**Serving rec:** run **35B-A3B Q6_K on a single V100** for a fast, low-latency
model — pairs well with the dense 27B Q6_K on the other V100 (one card each).

### Uncensored fine-tune smoke test — Qwen3.6-35B-A3B-Uncensored (HauhauCS-Aggressive, 2026-07-01)
Model: `HauhauCS/Qwen3.6-35B-A3B-Uncensored-HauhauCS-Aggressive` (same `qwen35moe`
arch, uncensored fine-tune, **reasoning model** with a vision mmproj available).
GGUFs in `/srv/ai/models/qwen3.6-35b-a3b/`. Live `llama-server` smoke test (not
llama-bench), single short request, cards under the **175 W cap**.

| Quant       | Size    | Layout                | VRAM        | pp t/s  | tg t/s | result |
|-------------|--------:|-----------------------|-------------|--------:|-------:|--------|
| Q4_K_M      | 21.2 GB | 1× V100 (idx1)        | 20.7 GB     | 147-196 | ~102   | ✓ correct |
| Q6_K_P      | 30.6 GB | 2× V100 (`-sm layer`) | 14.7+15.5 GB| ~107    | ~93    | ✓ correct |

**Findings:**
- **Q4_K_M on a single V100 is the practical default** — ~102 tg t/s, leaves the 2nd
  V100 free and ~11 GB headroom for context. Matches the ~97 tg of the unsloth Q6_K
  above (MoE speed is active-param-bound, not quant-bound).
- **Q6_K_P (30.6 GB) does NOT fit one V100 with usable context** → needs both cards
  via `-sm layer` (14.7+15.5 GB, well balanced). Costs the 2nd card + ~10% tg (93 vs
  102) for the higher-quality quant; the drop is PCIe cross-GPU traffic (PHB, no
  NVLink). Use only when Q6 quality is specifically wanted.
- **Reasoning model**: emits a thinking block first. Final answer is in the response
  `content`; chain-of-thought is in `reasoning_content`. Even a 3-word reply burns
  ~100-200 completion tokens on reasoning — budget `max_tokens` generously (≥256), or
  disable thinking (`/no_think` in the prompt, or `enable_thinking:false` template flag).
- Downloaded via the keyring-backed wrapper `scripts/hf-dl` (Xet backend, byte-exact).
- Temps stayed ~41 °C — a single short request doesn't stress the cards; sustained
  load would behave like the other 35B-A3B results above.

### Tensor-parallel / multi-GPU reality (measured 2026-07-01)
`nvidia-smi topo -m`: all GPU pairs = **PHB** (PCIe via CPU host bridge), **no NVLink**.
P2P test (`/tmp/p2ptest.cu`, cudaMemcpyPeer, 256MB) between the two V100s:
- **P2P peer access: ENABLED** both directions.
- **Inter-GPU bandwidth: ~5.2 GB/s** (vs NVLink 25-300 GB/s) — routed over PCIe
  gen3 through the CPU. This is the ceiling for any all-reduce.

**What "tensor parallelism" means in our tests:**
- llama.cpp **`-sm row` = tensor split** (splits each weight matrix + per-layer
  all-reduce). Tested: 4x slower prefill (dense), ~2x slower tg (MoE). This is the
  no-NVLink penalty hitting the 5.2 GB/s link every layer.
- llama.cpp **`-sm layer` = pipeline** (layers split across cards, tiny traffic).
  Tested: matches single-card speed.

**Conclusion:** TP *works* on the 2xV100 (P2P on, same sm_70) but is
**communication-bound**. Use it for **capacity** (models >32GB), not speed. For
single-stream latency, prefer **one model per card**. vLLM's NCCL TP=2 is more
optimized than llama.cpp row-split and *may* help under **batched/concurrent**
serving — retest when vLLM is brought up. P100 cannot join TP (arch/mem mismatch).

### coding context-window sweep (2026-07-02)

Qwen3.6-27B Q6_K on one V100-32GB, `--parallel 1 --flash-attn on`, f16 KV. Model's trained
context is 262144 (256k), so VRAM is the limit. KV grows ~65 MB per 1k tokens; the flash-attn
compute buffer is fixed (scales with u-batch, not prompt length), so load-time VRAM ≈ peak.

| ctx     | VRAM used | free    | notes                                   |
|---------|-----------|---------|-----------------------------------------|
| 32768   | ~23.3 GB  | ~9.4 GB | previous default                        |
| 131072  | 29.4 GB   | 3.3 GB  | meets Copilot BYOK ≥128k recommendation |
| 163840  | 31.5 GB   | 1.25 GB | earlier f16-KV pick — too tight (see below) |
| ≥172032 | —         | —       | exceeds 32 GB with f16 KV (would OOM)   |

Originally chose **163840 (160k)** with f16 KV, but that left only ~1.25 GB free — and a
large prompt's `-ub 1024` prefill compute buffer then couldn't allocate, so `coding` hit a
**CUDA OOM and crashed** on any prompt beyond a couple thousand tokens (`cuMemCreate ... out of
memory` during `graph_compute`). Fixed 2026-07-04 by switching coding to **q8_0 KV**
(`--cache-type-k q8_0 --cache-type-v q8_0`, near-lossless 8-bit): it halves KV, which both cures
the OOM and frees enough room to **raise context to 200k (204800)**. At 200k q8_0 the card sits
~29.8/32 GB (~3 GB headroom) and an 11k-token prompt prefills at ~790 t/s with no OOM. Coding
runs `--parallel 1` so the full window serves one agent (concurrent requests serialize — fine
for personal use).

### Prompt-processing (prefill) tuning — `--ubatch-size` (2026-07-02)

Raising `--ubatch-size` (`-ub`, default 512) speeds **prefill / time-to-first-token** (helps
large prompts, e.g. tool results injected into context). It does **not** change generation
speed. Cost = a larger CUDA compute buffer (VRAM). `llama-bench` on a V100:

| model              | -ub 512 | -ub 1024 | -ub 2048 | applied |
|--------------------|---------|----------|----------|---------|
| coding (27B Q6_K, 1×V100) | 746 t/s | **858 (+15%)** | 892 (+20%) | **`-ub 1024`** — with q8_0 KV @200k (~3 GB free) 1024 fits; 2048 risks OOM |
| chat (35B-A3B UD-Q6_K, 1×V100) | — | — | +~20% | **`-ub 2048`** — has ~4 GB headroom |
| big (27B BF16, 2×V100 layer-split) | **232 t/s** | 205 | 167 | **default 512** — larger *hurts* (inter-GPU sync) |

Key lesson: bigger `-ub` helps single-GPU models but **hurts layer-split multi-GPU** models.
`coding` at `-ub 1024` uses ≈ the same VRAM as 512 (free +15%). Verified both load without OOM.

### Gemma-4 benchmarks + context/ubatch tuning (2026-07-02)

`llama-bench` (`-p 2048 -n 128`, flash-attn on, `CUDA_DEVICE_ORDER=PCI_BUS_ID`). **Note:** without
`CUDA_DEVICE_ORDER=PCI_BUS_ID`, CUDA orders devices by *speed* (V100s first, P100 last) — the
opposite of nvidia-smi/llama-swap — so always export it when pinning a card for benchmarks.

**Throughput** (t/s):

| model | card | pp2048 ub512 | ub1024 | ub2048 | tg128 |
|-------|------|--------------|--------|--------|-------|
| Gemma-4-12B (dense) | **P100** | 368 | 324 | 458 | **30** |
| Gemma-4-12B (dense) | **V100** | 1526 | 1814 | **1987** | **71** |
| Gemma-4-31B (dense) | V100 | 583 | 697 | **760** | 34 |
| Gemma-4-26B-A4B (MoE) | V100 | 1486 | 1887 | **2269** | **110** |

- **P100 vs V100 (12B):** the V100 is ~4.3× faster prefill and ~2.35× faster generation. `fast`
  stays on the P100 anyway (frees both V100s for the big Qwen/Gemma models); 30 t/s is fine for
  chat, and the P100 is otherwise idle.
- **26B-A4B MoE is the fastest model on the box** — 110 t/s gen (only ~3.8B active params),
  beating even the dense 12B. Best quality/speed Gemma for daily use.
- **ubatch:** `-ub 2048` is optimal prefill for *all* single-GPU Gemmas (dense +28-30%, MoE +53%).
  Applied `-ub 2048` to `fast`, `gemma-31b`, `gemma-26b`.

**Context / VRAM.** All three Gemma-4 models are **256K-native** (`context_length 262144`) and use
**sliding-window attention** (1024 window, 5 SWA : 1 global layer), so KV cache grows very slowly —
only the 1-in-6 global layers hold full-length KV. Measured resident VRAM (f16 KV, `-ub` default):

| model | ctx 32k | 65k | 131k | 262k (full) | applied ctx |
|-------|---------|-----|------|-------------|-------------|
| 12B / P100 16GB | 8.8 | 9.3 | 10.4 | 12.6 GB | **131072** (10.8GB @ub2048; leaves P100 aux room) |
| 31B / V100 32GB | 23.2 | 25.8 | 31.0 | OOM | **131072** (q8_0 KV → 26.7GB @ub2048; f16 OOMs at 131k) |
| 26B-A4B / V100 32GB | 15.6 | 16.3 | 17.6 | 20.3 | **131072** (18.0GB @ub2048; full 256k also fits) |

Full 256K only costs +2-4 GB over 16K thanks to SWA. **31B needs `--cache-type-k/v q8_0`** (halves
KV, needs flash-attn) to reach 128k — f16 KV at 131k hits 31GB + compute buffer and OOMs; q8_0
brings it to ~26.7GB. The 12B and 26B-A4B have room to spare with f16 KV. Verified all three
co-resident after tuning: P100 10.8GB / V100#1 26GB (31B@131k) / V100#2 18.0GB, all answering.

## MTP speculative decode on our `chat` model — Qwen3.6-35B-A3B (2026-07-23)

Qwen trained a **Multi-Token-Prediction (MTP)** head directly into Qwen3.6-35B-A3B — a built-in
self-speculative-decode drafter (extra `blk.40.nextn.*` tensors) that proposes the next few
tokens for the model itself to verify in one pass. Our served `chat` GGUF
(`Qwen3.6-35B-A3B-UD-Q6_K.gguf`) was converted **without** it, so we never used it. Unsloth ships
the MTP-equipped file in a **separate** repo — `unsloth/Qwen3.6-35B-A3B-MTP-GGUF` — at the same
`UD-Q6_K` quant (30.0 GB vs our 29.3 GB; the ~0.7 GB delta is the embedded MTP head). Our stock
`llama.cpp` build already supports it via `--spec-type draft-mtp` (no separate draft model).

**This is a true apples-to-apples test: identical weights, identical engine, MTP off vs on**, so
any decode gain is the speculative head, not a smaller quant (unlike the pxq_llama "+30%" — see
`benchmark_pxq_llama.md` §14). One V100 (idx1), ctx 40960, q8_0 KV, `--parallel 1`,
batch/ubatch 2048, greedy; 256-token generations; prompt sweep **500 → 32k tokens**.
Harness: `scripts/mtp-bench.py`.

![MTP off vs on — decode and draft acceptance](img/mtp-qwen35-chat.png)

Steady-state at a 4k-token prompt:

| Config | Prefill @4k | **Decode @4k** | Δ decode | Draft accept | Peak VRAM |
|---|---:|---:|---:|---:|---:|
| **MTP off** (baseline) | 1182 t/s | **89.3 t/s** | — | — | 29.2 GB |
| MTP `n_max=1` | 1129 t/s | 109.0 t/s | **+22%** | 79% | 29.8 GB |
| **MTP `n_max=2`** | 1129 t/s | **117.8 t/s** | **+32%** | 69% | 29.9 GB |
| MTP `n_max=3` | 1125 t/s | 108.3 t/s | +21% | 62% | 29.9 GB |
| MTP `n_max=4` | 1124 t/s | 106.9 t/s | +20% | 52% | 30.0 GB |

Takeaways:

- **MTP is a real, lossless decode win on our actual daily model**: ~**+20–32%** decode at
  identical weights (peaks ~**+37–43%** at shorter 512-token prompts). Output is unchanged — the
  main model verifies every drafted token.
- **`n_max=2` is the sweet spot** (matches unsloth's recommendation). Deeper drafting
  (`n_max` 3–4) *lowers* acceptance (52–62%) — more wasted draft passes — and nets less.
- **Long context benefits *more*, not less.** Across the 500→32k sweep, `n_max=2` decode gain
  rises from **+32% @4k to +57% @32k** (116.8 vs 74.5 t/s baseline) — the baseline decode slows
  under the growing KV while the cheap MTP verify step does not. Acceptance is **U-shaped**: it
  dips through the 2–8k mid-range (~69%) then *recovers* to **~85–92% at 16–32k** as the
  low-entropy summary prompt becomes more predictable. The +32% @4k figure is a floor, not a
  ceiling, for long-context chat.
- **Prefill cost is negligible** here (~4%, 1182→1129 t/s) — much cheaper than the pxq_llama
  fork's MTP, which taxed prefill heavily (§14). Stock llama.cpp's in-model MTP only adds a small
  per-step draft.
- **VRAM cost is ~0.6–0.8 GB** (draft path + head). **Production fit:** our `chat` slot serves
  MTP at **ctx 98304 (96k)** — a near-full 90k prefill peaks **31.86 GB / 32 GB** (~0.9 GB
  headroom, measured). 128k would OOM with MTP, so this trades 32k of context for the speedup.
  `chat` runs alone on idx2 (comfyui-secure evicts it before image gen via the free_gpu hook), so
  the full-card peak is the real ceiling.
- **Acceptance here is optimistic**: the summarization prompt is low-entropy (highly
  predictable), so real chat/code will accept less and gain less than +32%. Still, even a
  conservative +15–20% is free throughput from a model swap + one flag.

**How to enable** (this is the shipped `chat` block — ctx capped at 96k to fit MTP):

```bash
llama-server \
  --model models/qwen3.6-35b-a3b-mtp/Qwen3.6-35B-A3B-UD-Q6_K.gguf \
  --ctx-size 98304 --cache-type-k q8_0 --cache-type-v q8_0 \
  --parallel 1 --batch-size 2048 --ubatch-size 2048 --flash-attn on \
  --spec-type draft-mtp --spec-draft-n-max 2
```

### MTP on the `coding` model — Qwen3.6-27B Q6_K (2026-07-23)

Same test, same method, on the dense **`coding`** model (`unsloth/Qwen3.6-27B-MTP-GGUF`
`Qwen3.6-27B-Q6_K.gguf`, byte-identical Q6_K weights + embedded `blk.64.nextn.*` head, +0.35 GB).
One V100 (idx1), q8_0 KV, `--parallel 1`, batch/ubatch 2048, flash-attn on;
ctx 40960 test, prompt sweep **500 → 32k tokens**.

![Coding MTP off vs on — decode and draft acceptance](img/mtp-qwen27-coding.png)

Decode throughput, MTP off vs on (steady-state at a ~4k-token prompt):

| Config | Prefill t/s | Decode t/s | Δ decode | Accept % | VRAM (@4k) |
| --- | --- | --- | --- | --- | --- |
| **MTP off** (baseline) | 857 t/s | **22.6 t/s** | — | — | 23.8 GB |
| MTP `n_max=1` | 813 t/s | 36.1 t/s | **+60%** | 88% | 24.4 GB |
| **MTP `n_max=2`** | 813 t/s | **40.4 t/s** | **+79%** | 86% | 24.6 GB |
| MTP `n_max=3` | 811 t/s | 41.5 t/s | +84% | 78% | 24.7 GB |
| MTP `n_max=4` | 812 t/s | 47.1 t/s | +108% | 82% | 24.8 GB |

Takeaways:

- **MTP is a much bigger win on `coding` than on `chat` (+79% vs +32%).** The dense 27B is
  memory-bandwidth-bound (~22.7 t/s baseline) *and* has very high draft acceptance (~86–88%), so
  each cheap draft step lands far more often than on the already-fast MoE `chat`. `n_max=2` is the
  safe sweet spot; `n_max=3/4` post higher peaks but with lower/erratic acceptance.
- **Prefill cost ~5%** (857→813 t/s) — negligible, as with `chat`.
- **Long context benefits *more*.** Across the 500→32k sweep the `n_max=2` gain *rises* to
  **+92% @32k** (37.5 vs 19.5 t/s) as draft acceptance climbs to ~100% on the low-entropy
  summary prompt — the dense 27B stays bandwidth-bound under the growing KV while the cheap
  MTP verify step does not.
- **VRAM ceiling forces a ctx trade.** MTP adds an extra ~1 GB compute buffer, so the old **200k**
  context **OOMs** with MTP. Measured ctx-ceiling (MTP `n_max=2`, near-full prefill peak):

  | ctx | Peak VRAM | Free | Fits? |
  | --- | --- | --- | --- |
  | 204800 (200k) | — | — | ❌ OOM (needs +1072 MiB it can't get) |
  | **184320 (180k)** | 32.02 GB | **~0.75 GB** | ✅ (shipped) |
  | 163840 (160k) | 31.02 GB | ~1.75 GB | ✅ |
  | 131072 (128k) | 29.42 GB | ~3.35 GB | ✅ |

  We ship **180k** — the max that fits, matching the thin-margin precedent set by the `chat` slot.
  KV scales ~48.8 MiB / 1k ctx; decode is flat ~40.7 t/s across all fitting ctx sizes. `coding`
  runs alone on idx1 (comfyui-open evicts it before image gen via the free_gpu hook), so the
  full-card peak is the real ceiling.

**How to enable** (the `coding` block as shipped 2026-07-23 — ctx capped at 180k to fit MTP):

```bash
llama-server \
  --model models/qwen3.6-27b-mtp/Qwen3.6-27B-Q6_K.gguf \
  --ctx-size 184320 --cache-type-k q8_0 --cache-type-v q8_0 \
  --parallel 1 --batch-size 2048 --ubatch-size 2048 --flash-attn on \
  --spec-type draft-mtp --spec-draft-n-max 2
```

> **Since then:** `n_max` 2→3 on 2026-07-25 ([sweep below](#mtp-draft-depth-sweep-on-coding--shipping-n_max-23-2026-07-25)),
> and on 2026-08-15 the slot moved to **Qwen3.8-27B Q6_K at 163840 ctx** with
> `reasoning_effort=medium` ([ADR-0029](adr/0029-qwen3.8-27b-migration.md)). The live block is in
> `config/llama-swap.base.yaml`.

> MTP is a **single-stream latency** win, so the `agentic` mode (which runs `coding` as a P=2
> throughput pool) overrides back to the non-MTP Q6_K file at 200k with spec off; `heavy-coding`
> keeps MTP on the single-slot interactive `coding` primary.
> *(Update 2026-10-15: the pools no longer swap files — they load the base NVMe file with MTP
> off; fit, switch-time and MTP-vs-`--parallel` data in ADR-0015's 2026-10-15 addendum.)*

### Chaining `ngram-mod` before `draft-mtp` on the `coding` slot (2026-07-25)

A reader of the MTP benchmarks suggested chaining a **model-free n-gram drafter ahead of MTP**
on a coding slot:

```bash
--spec-type draft-mtp,ngram-mod --spec-draft-p-min 0.85 --spec-draft-n-max 4 \
  --spec-ngram-mod-n-match 24 --spec-ngram-mod-n-min 8 --spec-ngram-mod-n-max 16
```

Our stock build (b9850) supports the comma-list `--spec-type` and the `--spec-ngram-mod-*` flags.
`ngram-mod` proposes drafts by matching the **generated suffix against the context history** — so
it only helps when the model **echoes** its input (large diffs, "return the whole file", refactors,
boilerplate), and does nothing for freshly-generated prose/logic. To expose that, `mtp-bench.py`
grew a `--prompt code` mode (an echo-heavy "reproduce this module verbatim" prompt) alongside the
default generative `summary` prompt, plus a `--spec-type` override. A/B on `coding`
(Qwen3.6-27B Q6_K, V100 idx1, ctx 40960, q8_0 KV, 512-tok gens, temp 0) — **decode tok/s (accept%)**:

| prompt | size | off | `draft-mtp` n2 (shipped) | `draft-mtp` n4 | `draft-mtp,ngram-mod` n4 |
|--------|-----:|----:|-------------------------:|---------------:|-------------------------:|
| **code** (echo-heavy) | ~5k  | 21.8 | 42.6 (100%) | 53.2 (100%) | **64.9 (74%)** |
| **code** (echo-heavy) | ~21k | 20.1 | 38.8 (100%) | 48.3 (100%) | **58.2 (73%)** |
| summary (generative)  | ~4k  |  —   | 40.6 (86%)  | 47.3 (82%)  | **32.1 (66%)** |
| summary (generative)  | ~16k |  —   | 41.4 (100%) | 44.0 (82%)  | 51.4 (92%)† |

**Takeaways:**
- **On echo-heavy coding, `ngram-mod` is a genuine, isolated win.** Separating it from the
  `n_max` 2→4 bump: ngram adds **+22 % over `draft-mtp` n4** and **+52 % over the shipped n2**
  (**+198 % vs off**) at ~5k, holding to +50 %/+20 % at ~21k. `ngram-mod` proposes long verbatim
  spans that get accepted in bulk, so per-token accept **drops** (74 %) while throughput jumps —
  accept% is misleading here; look at tok/s.
- **It can hurt pure generative short-context** (−32 % vs `draft-mtp` n4 @4k summary): with no echo
  to match, rejected n-gram drafts waste decode steps. († the 16k "gain" is an artifact of the
  synthetic filler prompt degenerating into repetition, which `ngram-mod` then matches — not a real
  generative win.)
- **Side finding (now shipped as `n_max=3`):** simply raising MTP `n_max` above 2 helped *both*
  workloads unconditionally. This was validated on the full 500→32k sweep below and the `coding`
  slot now ships `--spec-draft-n-max 3`.
- The suggested `--cache-type-k-draft/v-draft q4_0` are **no-ops for this slot** — they quantize a
  *separate draft model's* KV cache, but `coding` uses an **embedded** MTP head + the model-free
  `ngram-mod`, so there is no draft-model KV to quantize. Omitted here.

**Decision:** the daily `coding` slot serves a **mix** of echo and generative work, so blanket
`ngram-mod` is not shipped (risks ~30 % regressions on generative turns). It's best as an **opt-in
for edit/refactor-heavy sessions** (candidate: a `coding-edit` mode overlay). The deeper-MTP side
finding *was* worth shipping — see the sweep below.

Data: `docs/data/mtp/coding-ngram-hybrid.csv`. Reproduce:

```bash
M=models/qwen3.6-27b-mtp/Qwen3.6-27B-Q6_K.gguf
# echo-heavy code prompt: off + shipped MTP n2 + deeper n4
python3 scripts/mtp-bench.py --model $M --gpu 1 --ctx 40960 --ubatch 2048 \
  --prompt code --sizes 4096,16384 --gen 512 --nmax 0 2 4 --label coding-code --no-restore
# hybrid: ngram-mod ahead of MTP
python3 scripts/mtp-bench.py --model $M --gpu 1 --ctx 40960 --ubatch 2048 \
  --prompt code --sizes 4096,16384 --gen 512 --nmax 4 --label coding-code --no-restore \
  --spec-type "draft-mtp,ngram-mod" \
  --extra "--spec-draft-p-min 0.85 --spec-ngram-mod-n-match 24 --spec-ngram-mod-n-min 8 --spec-ngram-mod-n-max 16"
```

### MTP draft-depth sweep on `coding` — shipping `n_max` 2→3 (2026-07-25)

The ngram A/B incidentally showed that deeper MTP (`n_max` > 2) helps *both* echo and generative
work, so I validated it properly before touching the shipped default. Full **500→32k** sweep,
`n_max ∈ {0,2,3,4}`, on both the echo `code` and generative `summary` prompts (Qwen3.6-27B Q6_K,
V100 idx1, ctx 40960, q8_0 KV, 512-tok gens, temp 0):

![coding MTP n_max sweep](img/mtp-coding-nmax-sweep.png)

Mean decode tok/s across the sweep (and per-cell regressions vs the shipped `n2`):

| prompt | `n2` (was) | `n3` (new) | `n4` | cells below `n2` |
|--------|-----------:|-----------:|-----:|------------------|
| code (echo)      | 41.0 | **44.8** (+9 %) | 46.4 (+13 %) | `n3`: none · `n4`: 1 (@1.3k: 36.5 vs 43.3) |
| summary (generative) | 40.2 | **42.5** (+6 %) | 45.1 (+12 %) | `n3`: none · `n4`: none |

**Why `n3`, not `n4`:**
- `n3` beats `n2` in **every one of the 13 cells** (both prompts) — a clean, monotonic upgrade with
  no regressions.
- `n4` has a higher *average* but **regresses at some sizes** (draft over-shoot — e.g. code @1.3k
  drops to 36.5 vs `n2`'s 43.3, accept 59 %), so it's not a safe unconditional default.
- **VRAM at the production 180k ctx** (measured, near-full prefill peak): `n2` 32.02 GB → `n3`
  ~32.18 GB → `n4` 32.32 GB on the 32 GB card. `n3` keeps ~0.6 GB headroom; `n4` leaves only
  ~0.45 GB — too tight for a card that already runs near-full.
- A temp-0.7 spot check confirmed `n3`/`n4` still beat `n2` under realistic sampling (echo stays
  ~100 % accept; generative accept falls to ~65-86 % but throughput still wins) — no repeat of the
  `n=5` @ T1 slowdown seen in the prompt-type/temperature study.

Shipped: `config/llama-swap.base.yaml` `coding` block → `--spec-draft-n-max 3` (daily/heavy-coding
inherit; `agentic` still strips MTP for its P=2 pool). Data: `docs/data/mtp/coding-nmax-sweep.csv`.

```bash
M=models/qwen3.6-27b-mtp/Qwen3.6-27B-Q6_K.gguf
python3 scripts/mtp-bench.py --model $M --gpu 1 --ctx 40960 --ubatch 2048 \
  --gen 512 --nmax 0 2 3 4 --prompt code    --label coding-nmax-code --no-restore
python3 scripts/mtp-bench.py --model $M --gpu 1 --ctx 40960 --ubatch 2048 \
  --gen 512 --nmax 0 2 3 4 --prompt summary --label coding-nmax-sum  --no-restore
```

### MTP on the `big` model — Qwen3.6-27B UD-Q6_K_XL, **dual-V100 split** (2026-07-23)

`big` is the max-quality dense 27B split across **both** V100s (`--split-mode layer`,
f16 KV, `--parallel 1`, 256k ctx). The open question was whether the `draft-mtp`
self-speculative path even *works* across a layer split between two GPUs — the earlier
`chat`/`coding` tests only exercised a single card. It does. Swapped to
`unsloth/Qwen3.6-27B-MTP-GGUF` `Qwen3.6-27B-UD-Q6_K_XL.gguf` (byte-identical UD-Q6_K_XL
weights + embedded `blk.64.nextn.*` head, +0.38 GB). Apples-to-apples, both V100s
(idx1+idx2), ctx 40960 test, **f16 KV**, `--split-mode layer`, `--parallel 1`, flash-attn on;
prompt sweep **500 → 32k tokens**.

![big MTP off vs on — decode and draft acceptance](img/mtp-qwen27-big.png)

Decode throughput, MTP off vs on (steady-state at a ~4k-token prompt):

| Config | Prefill t/s | Decode t/s | Δ decode | Accept % | VRAM (@4k, both cards) |
| --- | --- | --- | --- | --- | --- |
| **MTP off** (baseline) | 879 t/s | **23.8 t/s** | — | — | 29.2 GB |
| MTP `n_max=1` | 822 t/s | 37.2 t/s | **+56%** | 88% | 31.1 GB |
| **MTP `n_max=2`** | 819 t/s | **41.5 t/s** | **+74%** | 86% | 31.2 GB |

Takeaways:

- **The dual-card layer-split MTP path works and is a big win (+75%).** Baseline decode is
  low (~24 t/s) because the inter-GPU layer split caps utilization at ~47%; MTP verifies cheap
  drafted tokens "for free" in that idle compute, lifting decode to ~42 t/s with the *same*
  ~86–88% acceptance the dense 27B posts on a single card. `n_max=2` is again the sweet spot.
- **Prefill cost ~7%** (879→819 t/s) — a bit higher than the single-card slots but negligible
  against the decode gain for `big`'s overnight long-context use.
- **Long context benefits *more*.** The `n_max=2` gain grows to **+95% @32k** (41.0 vs 21.0 t/s)
  at ~100% acceptance — the layer-split's idle compute verifies drafts for free even as the KV
  fills, so the win widens with context.
- **No context trade-off.** MTP adds only ~1.8 GB total across the two cards (~31 GB / 64 GB at
  32k). `big` keeps its full **262144 (256k)** native ctx — VRAM headroom is ample on the pair.

**How to enable** (the `big` block as shipped 2026-07-23):

```bash
CUDA_VISIBLE_DEVICES=1,2 llama-server \
  --model models/qwen3.6-27b-mtp/Qwen3.6-27B-UD-Q6_K_XL.gguf \
  --ctx-size 262144 --cache-type-k f16 --cache-type-v f16 \
  --split-mode layer --parallel 1 --flash-attn on \
  --spec-type draft-mtp --spec-draft-n-max 2
```

> **Since 2026-08-15** the slot runs **Qwen3.8-27B UD-Q8_K_XL** with the same split/KV/MTP flags
> plus `reasoning_effort=medium` ([ADR-0029](adr/0029-qwen3.8-27b-migration.md)); the live block is
> in `config/llama-swap.base.yaml`.

> `big` is `--parallel 1` in every serving mode (it preempts `coding`+`chat`), so MTP applies
> unconditionally — no mode overlay overrides it.

### MTP on the `fast` model — Gemma-4-26B-A4B MoE, **separate draft head** (2026-07-23)

> **Historical (P100):** the P100 died 2026-07-27 (ADR-0017). The `draft-mtp` path crashes on the
> Maxwell Titan X stopgap, so every idx0 model runs without its draft until a 16 GB+ card returns.

Unlike Qwen3.6 (embedded `nextn` head), **Gemma-4 has no embedded MTP head** — self-spec
uses a **separate ~460 MB `gemma4-assistant` draft model** (`--model-draft` +
`--spec-type draft-mtp`), the same mechanism `fast-uncensored` already uses for the 12B.
Pulled `ironbcc/gemma-4-26B-A4B-it-MTP-GGUF` assistant heads (Q8_0 462 MB, Q4_K_M 325 MB;
vocab-matched to our `it-qat` base) and benchmarked both. P100 (idx0), ctx 33280 test (16 GB card),
f16 KV, ub1024, `--parallel 1`, `--reasoning-budget 0`, `--n-gpu-layers-draft 99`; prompt sweep
**500 → 32k tokens**.

![fast MTP off vs on — decode and draft acceptance](img/mtp-gemma26-fast.png)

Decode throughput (steady-state at a ~4k-token prompt):

| Config | Decode t/s | Δ decode | Accept % | VRAM (@4k) |
| --- | --- | --- | --- | --- |
| **MTP off** (baseline) | **59.4 t/s** | — | — | 15.0 GB |
| **Q8 draft, `n_max=1`** | **83.8 t/s** | **+41%** | 85–100% | 15.6 GB (~0.4 GB free) |
| Q8 draft, `n_max=2` | 82.5 t/s | +39% (erratic) | 56–85% | 15.6 GB |
| Q4 draft, `n_max=1` | 81.9 t/s | +38% | 85–100% | 15.4 GB (~0.6 GB free) |
| Q4 draft, `n_max=2` | 73.4 t/s | +24% (erratic) | 56–85% | 15.4 GB |

Takeaways:

- **MTP works on the MoE too — a solid ~+40% decode** (~60 → ~84 t/s), lossless. Smaller than
  the dense wins (coding +79%, big +75%) because the MoE fires only ~3.8B params/token so it is
  far less bandwidth-starved, but still a clear latency win for the always-on chat slot.
- **`n_max=1` is the sweet spot.** The 1-token assistant head drafts a single token with high
  acceptance (~78–98%); `n_max=2` drops acceptance to ~56% on short prompts and gets erratic.
- **Q8 vs Q4 draft: near-identical decode at `n_max=1`.** Q8 (462 MB) lands at ~84 t/s, Q4
  (325 MB) at ~82 t/s. We **ship Q8** — the P100 is dedicated to `fast` while this model is loaded,
  so we spend the VRAM on the higher-precision draft head (still ~0.4 GB free at a 32k prompt). Q4
  is the fallback if headroom ever gets tight.
- **Long context stays positive.** The `n_max=1` gain narrows from +41% @4k to **+32% @32k**
  (68 vs 52 t/s) — smaller than the dense slots since the MoE fires only ~3.8 B params/token, but
  never negative across the full 500→32k range.

**How to enable** (the P100 `fast` block as shipped 2026-07-23):

```bash
CUDA_VISIBLE_DEVICES=0 llama-server \
  --model models/gemma-4-26b-a4b/gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf \
  --ctx-size 32768 --parallel 1 --batch-size 2048 --ubatch-size 1024 \
  --reasoning-budget 0 --flash-attn on \
  --model-draft models/gemma-4-26b-a4b/mtp-draft/gemma-4-26B-A4B-it-assistant-Q8_0.gguf \
  --spec-type draft-mtp --spec-draft-n-max 1 --n-gpu-layers-draft 99
```

> MTP is single-stream only, so the `agentic`/`heavy-coding` overlays (which run `fast` as a
> P=2 worker pool) strip the draft via `spec: none` — the mode renderer now also removes the
> separate `--model-draft` / `--n-gpu-layers-draft` flags, not just `--spec-type`.

> **Retired 2026-07-27:** the P100 died ([ADR-0017](adr/0017-p100-hbm-ecc-death-titan-x-stopgap.md)).
> idx0 is now a 12 GB GTX Titan X (sm_52), which can't hold this MoE and crashes on the `draft-mtp`
> path, so the slot — renamed `small` on 2026-08-24 — runs dense Gemma-4-12B with no draft. The
> recipe is kept for when a 16 GB+ card returns to idx0.

### MTP on the `fast-12b` model — Gemma-4-12B dense, separate draft head (2026-07-23)

> **Historical (P100):** the P100 died 2026-07-27 (ADR-0017). The same 12B now serves as `small`
> on the Titan X stopgap, without its draft (`draft-mtp` crashes on Maxwell).

The dense 12B fallback. Same separate-`gemma4-assistant`-draft mechanism as `fast`, but
because it is a **dense** model it is bandwidth-bound (~28 t/s baseline) with very high draft
acceptance — so MTP wins big, like the dense `coding` slot. Draft:
`Janvitos/gemma-4-12B-it-qat-assistant-MTP-Q8_0-GGUF` (465 MB, vocab-matched). P100 (idx0),
ctx 40960 test, f16 KV, ub2048, `--parallel 1`, `--reasoning-budget 0`, `--n-gpu-layers-draft 99`;
prompt sweep **500 → 32k tokens**.

![fast-12b MTP off vs on — decode and draft acceptance](img/mtp-gemma12-fast12b.png)

Decode throughput (steady-state at a ~4k-token prompt):

| Config | Decode t/s | Δ decode | Accept % | VRAM (@4k) |
| --- | --- | --- | --- | --- |
| **MTP off** (baseline) | **23.6 t/s** | — | — | 9.0 GB |
| **`n_max=1`** | **40.3 t/s** | **+71%** | 92% | 9.8 GB (~6.2 GB free) |
| `n_max=2` | 40.7 t/s | +72% | 87% | 9.8 GB |
| `n_max=3` | 41.3 t/s | +75% | 85% | 9.8 GB |
| `n_max=4` | 45.2 t/s | +92% | 86% | 9.8 GB |

Takeaways:

- **~+71% decode** (24 → 40 t/s), lossless — far bigger than the MoE `fast` (+41%) because the
  dense 12B fires all its params per token (bandwidth-bound) and the assistant head lands ~85–99%.
- **`n_max=1` is the shipped conservative pick.** Higher n_max posts bigger peaks (n=4 ~+92% @4k)
  at only slightly lower acceptance (~86%), but n=1 is the safe single-token draft that holds ~92%
  acceptance across the whole 500→32k range. Gains stay large at long context (**+62–78% @32k**).
- **VRAM is a non-issue.** The 465 MB Q8 draft costs ~0.8 GB (~9.8 GB / 16 GB); the full
  128k context and P100 co-hosting headroom are unaffected.

**How to enable** (the `fast-12b` block as shipped 2026-07-23):

```bash
CUDA_VISIBLE_DEVICES=0 llama-server \
  --model models/gemma-4-12b/gemma-4-12B-it-qat-UD-Q4_K_XL.gguf \
  --ctx-size 131072 --parallel 1 --batch-size 2048 --ubatch-size 2048 \
  --reasoning-budget 0 --flash-attn on \
  --model-draft models/gemma-4-12b/mtp-draft/gemma-4-12B-it-qat-assistant-MTP-Q8_0.gguf \
  --spec-type draft-mtp --spec-draft-n-max 1 --n-gpu-layers-draft 99
```

> `fast-12b` is a `--parallel 1` fallback with no mode overlay override, so MTP applies in every
> serving mode.

> **Since the P100 died (2026-07-27):** this 12B became the idx0 stopgap model itself — today's
> `small` slot on the 12 GB Titan X runs it at **32768 ctx with no draft** (the Titan X crashes on
> `draft-mtp`), and the separate `fast-12b`/`small-12b` alias was dropped on 2026-10-15 as a
> duplicate. Live block: `config/llama-swap.base.yaml`.

### MTP on the uncensored `chat-uncensored-q6` model — Qwen3.6-35B-A3B heretic (2026-07-23)

Our uncensored slot ran the **HauhauCS-Aggressive** abliteration of Qwen3.6-35B-A3B, which has
**no MTP variant** (HauhauCS only ships MTP for their Gemma models), and Qwen's MTP head is
*embedded* — you can't bolt a separate draft onto abliterated weights. To get MTP here we swapped
the abliteration lineage to **`Qwen3.6-35B-A3B-uncensored-heretic-Native-MTP-Preserved`**
(repo `TopherAU/…-GGUF`), which explicitly preserves the native `blk.40.nextn.*` head. Same
in-model mechanism as `chat` (`--spec-type draft-mtp`, no separate draft file). The heretic **Q6_K
is 29.3 GB — 1.3 GB *smaller* than the old HauhauCS Q6_K_P (30.6 GB)** — so despite MTP's ~0.7 GB
buffer the tight Q6 slot has *more* headroom than before. Single V100 (idx1), q8_0 KV, ub2048,
`--parallel 1`; ctx 40960 test, prompt sweep **500 → 32k tokens**. Harness: `scripts/mtp-bench.py`.

> We benchmarked a Q4_K_M of the same heretic model too (256k-capable, +30% decode) but **dropped
> it to save disk** — the Q6 is the sole uncensored slot.

![q6 MTP off vs on](img/mtp-qwen35-uncensored-q6.png)

Decode throughput, MTP off vs on (steady-state at a ~4k-token prompt) — **`chat-uncensored-q6`**
(Q6_K, 29.3 GB):

| Config | Decode t/s | Δ decode | Accept % | VRAM (@4k test) |
| --- | --- | --- | --- | --- |
| **MTP off** (baseline) | **90.9 t/s** | — | — | 29.2 GB |
| `n_max=1` | 110.8 t/s | +22% | 83% | 29.8 GB |
| **`n_max=2`** | **129.9 t/s** | **+43%** | 91% | 29.8 GB |

Takeaways:

- **~+43% decode**, lossless — right in the MoE MTP band (`chat` got +32%), since Qwen3.6-35B-A3B
  fires only ~3 B active params/token. We ship **`n_max=2`**.
- **Holds at long context.** The `n_max=2` gain stays **+42% @32k** (109.4 vs 76.9 t/s) at ~88%
  acceptance across the 500→32k sweep — the same flat MoE profile as `chat`.
- **Fits at full 128k production context with MTP** (measured live via the router): **128k = 31.7 GB
  / 32 GB** (~1.1 GB headroom — still the ragged slot, but the smaller heretic weights keep 128k
  viable where the old 30.6 GB Q6_K_P left almost nothing). Do NOT raise ctx further.
- **This is a model swap, not just a flag** — the uncensoring persona changes from HauhauCS-Aggressive
  to the heretic lineage. Approved by the owner as the only path to MTP on this slot.

**How to enable** (shipped `chat-uncensored-q6` block):

```bash
CUDA_VISIBLE_DEVICES=1 llama-server \
  --model models/qwen3.6-35b-a3b/Qwen3.6-35B-A3B-uncensored-heretic-Native-MTP-Preserved-Q6_K.gguf \
  --ctx-size 131072 --cache-type-k q8_0 --cache-type-v q8_0 \
  --parallel 1 --batch-size 2048 --ubatch-size 2048 \
  --spec-type draft-mtp --spec-draft-n-max 2
```

> The uncensored slot is `--parallel 1` with no mode overlay override, so MTP applies in every
> serving mode.

### MTP on the `gemma-31b` model — Gemma-4-31B dense, separate draft head (2026-07-23)

The max-quality dense Gemma comparison slot. Same separate-`gemma4-assistant`-draft mechanism as
`fast`/`fast-12b`, and as a **dense** 31B it is heavily bandwidth-bound — so MTP delivers the
**biggest win of the whole rollout**. Draft: `NotMe404/gemma-4-31b-it-assistant-mtp-gguf` (Q8_0,
491 MB, vocab-matched at 262144 tokens). Single V100 (idx1), ctx 40960 test, q8_0 KV, ub2048,
`--parallel 1`, `--reasoning-budget 0`, `--n-gpu-layers-draft 99`; prompt sweep **500 → 32k tokens**.

![gemma-31b MTP off vs on — decode and draft acceptance](img/mtp-gemma31.png)

Decode throughput, MTP off vs on, across prompt lengths (t/s), with steady-state at ~4k:

| n_max | @512 | @2048 | **@4k (steady)** | Δ steady | Accept @4k |
| --- | --- | --- | --- | --- | --- |
| **off** (baseline) | 30.7 | 29.1 | **28.0** | — | — |
| 1 | 44.5 | 44.2 | 41.8 | +49% | 100% |
| 2 | 43.4 | 49.9 | 48.5 | +73% | 100% |
| **3** | **53.7** | 56.6 | **56.4** | **+101%** | 100% |
| 4 | 45.3 | 59.5 | 64.2 | +129% | 99.5% |
| 5 | 44.7 | 59.9 | 69.1 | +147% | 99.1% |
| 6 | 39.8 | 62.5 | 72.0 | +157% | 98.6% |

Takeaways:

- **~+101% decode** (28 → 56.4 t/s) at **n_max=3** — the assistant head lands ~90–100% acceptance
  because the dense 31B is highly predictable, so each verify step commits several tokens.
- **n=3 is the robust production pick.** Higher n_max posts bigger *steady-state* numbers (up to
  +157% at n=6) but **craters on shorter / less-predictable prompts** — acceptance at a 512-token
  prompt falls to ~50% (n=4) → ~40% (n=6), dragging real decode *below* n=3. n=3 is the only setting
  that is at or near the top across **every** prompt length (it is the outright best at 512 tokens).
- **At 32k the case for n=3 gets *stronger*.** Long-prompt acceptance for the high-n settings
  collapses (n=5 → 60%, n=6 → 61% @32k), so n=3 (+79% @32k, ~83% accept) leads the field where the
  aggressive settings fall behind — the opposite of their short-prompt peaks.
- **VRAM is a non-issue.** The 491 MB Q8 draft costs ~1.2 GB; full 128k production context loads at
  **28.1 GB / 32 GB** (measured live via the router, ~4.6 GB headroom).

**How to enable** (this is the shipped `gemma-31b` block):

```bash
CUDA_VISIBLE_DEVICES=1 llama-server \
  --model models/gemma-4-31b/gemma-4-31B-it-qat-UD-Q4_K_XL.gguf \
  --ctx-size 131072 --cache-type-k q8_0 --cache-type-v q8_0 \
  --parallel 1 --batch-size 2048 --ubatch-size 2048 \
  --model-draft models/gemma-4-31b/mtp-draft/gemma4-31B-it-assistant-Q8_0.gguf \
  --spec-type draft-mtp --spec-draft-n-max 3 --n-gpu-layers-draft 99
```

> `gemma-31b` is a `--parallel 1` comparison slot with no mode overlay override, so MTP applies in
> every serving mode.

### MTP benefit by prompt type & temperature — is "MTP hurts creative writing" a Metal artefact? (2026-07-24)

A Mac-Studio user (M2 Ultra, **Metal** backend) reported that with Qwen3.6-27B, MTP
speculative decode **helps for coding but *hurts* creative writing** even with params
tuned for their machine — MTP head n=5 gave 1.35× on code (temp=0) but **0.91×** on
creative writing (temp=1), and a 0.8B drafter at n=20 was worse still (0.88×). The
question: is that a **Metal-platform** quirk, or an intrinsic property of the prompt
type / sampling temperature that should reproduce anywhere?

We reproduced it on our **CUDA/V100** platform with the same model class (our `coding`
slot, `Qwen3.6-27B-Q6_K` with the embedded `nextn` MTP head). Their test *bundles*
content with temperature (code=temp0, prose/creative=temp1), so to disentangle the two
we ran the **full matrix**: `{code, technical-prose, creative} × {temp 0, temp 1} ×
{baseline, MTP n=2, MTP n=5}`, single V100 (idx1), ctx 8192, q8_0 KV, 320-token
generations. Because Qwen3.6 is a reasoning model, we **disabled thinking** (prefilled
empty `<think></think>`) so decode is measured over the *actual* code/prose/creative
tokens, not uniform reasoning text. Harness: `scripts/mtp-scenario-bench.py`.

![MTP benefit by prompt type & temperature](img/mtp-scenario-sweep.png)

Decode tok/s (speedup vs the flat ~22.3 t/s baseline) and draft acceptance:

| Prompt type | Temp | Baseline | MTP n=2 (accept) | MTP n=5 (accept) |
| --- | --- | --- | --- | --- |
| **code** | 0 | 22.4 | 42.6 (**+90%**, 94.5%) | 48.5 (**+116%**, 80.4%) |
| **code** | 1 | 22.4 | 42.6 (+90%, 94.5%) | 47.8 (+113%, 78.9%) |
| technical-prose | 0 | 22.3 | 36.6 (+64%, 73.9%) | 33.4 (+50%, 49.0%) |
| technical-prose | 1 | 22.3 | 34.7 (+55%, 67.3%) | 30.8 (+38%, 43.6%) |
| **creative** | 0 | 22.3 | 32.8 (+47%, 60.8%) | 25.0 (+12%, 31.4%) |
| **creative** | 1 | 22.3 | 29.4 (+31%, 49.4%) | **21.9 (−2%, 25.1%)** |

Findings:

- **It reproduces on CUDA — so it is *not* a Metal artefact.** At the aggressive `n=5`,
  **creative writing at temp=1 nets 21.9 t/s vs 22.3 baseline (0.98×) — an actual
  slowdown**, the same direction as the reporter's 0.91×. The cause is universal to
  speculative decode: MTP only wins when drafted tokens are *accepted*; rejected drafts
  are wasted verify compute. The backend doesn't change that arithmetic.
- **Two independent axes drive acceptance down.** (1) **Content predictability** — even
  at temp=0, acceptance falls code 94% → prose 74% → creative 61% (n=2). Code has highly
  predictable structure (syntax, boilerplate) the MTP head nails; prose and especially
  creative writing are higher-entropy. (2) **Temperature** — raising temp 0→1 diverges the
  *sampled* token from the greedy draft, dropping creative acceptance 61%→49% (n=2). Both
  compound.
- **`n_max` is a risk dial, and higher is not "more tuned" — it's more aggressive.** A big
  `n` amplifies both outcomes: on code it extends the accepted run (n=5 → +116%), but on
  low-acceptance content it drafts long chains that get rejected, so the wasted work
  *exceeds* the savings and decode drops **below baseline**. This is exactly why the
  reporter's n=5 / n=20 configs hurt their non-code cases hardest.
- **The then-shipped `n_max=2` never regresses.** Across every cell its worst case is creative
  temp=1 at **+31%** (29.4 t/s); it's +90% on code. The conservative `n=2` captures most
  of the code win while staying safe on prose/creative — vindicating the daily setting.

**Verdict:** the "MTP hurts creative writing" report is **real and platform-independent** —
it's the prompt type (token predictability) and sampling temperature governing draft
acceptance, not the Metal backend. Keep `--spec-draft-n-max 2` for a mixed workload; only
push `n_max` higher on a code-dominated, low-temperature slot where acceptance stays ≳80%.

> *Update 2026-07-25:* the `coding` slot now ships `n_max=3` — the
> [draft-depth sweep](#mtp-draft-depth-sweep-on-coding--shipping-n_max-23-2026-07-25) found n3
> beats n2 in all 13 cells (code and generative prompts, plus a temp-0.7 spot check). `chat` and
> `big` stay at n2. n3 was not run through this creative/temp-1 matrix; the n=5 rows above show
> where deeper drafting starts to hurt.

**Reproduce:**

```bash
# full matrix (3 prompt types × 2 temps × {baseline, n=2, n=5}) on V100 idx1:
python3 scripts/mtp-scenario-bench.py --nmax 0 2 5 --temps 0 1 --gen 320
# chart:
venvs/comfyui/bin/python scripts/mtp-scenario-plot.py
```

Data: `docs/data/mtp/scenario-sweep.csv`.

## Output-quality benchmark — GSM8K across the served roster (2026-07-24)

Having verified the **speed** wins (MTP, `--parallel`, quant choices), this pass measures
**output quality** across every model in the daily llama-swap roster, to confirm those
speedups did not come with an accuracy regression and to rank the models on a reasoning task.

**Task:** GSM8K (grade-school math word problems), **5-shot CoT, greedy** (`temperature=0`),
scored by `exact_match` (flexible-extract). Driven through the reusable harness
`scripts/lm-eval-run.sh` (lm-evaluation-harness → OpenAI-compatible chat endpoint). GSM8K is
generative because llama.cpp's server returns no prompt-token logprobs (loglikelihood tasks
like hellaswag/winogrande can't run) and gemma-4's batched-eval path is broken in our build —
but its server *generation* is correct, so generative GSM8K is the portable quality proxy.

**How it was run:** accuracy is independent of GPU/parallelism, so instead of the slow single-slot
daily servers we spun up dedicated stock `llama-server` instances (`--parallel 6–8`) on the two
V100s in parallel, one model at a time — see `scripts/roster-gsm8k-eval.sh`. Reasoning models
(Qwen3.6 thinking + gemma reasoning-on) used `max_gen_toks=6144` and `until=<|im_end|>` so the
task's default stop strings don't fire inside the thinking phase; non-reasoning models used
`max_gen_toks=512`. Weights/quant match production; MTP draft heads were omitted (lossless — they
don't change greedy output). Reasoning models were run at n=100, non-reasoning at n=200.

| served model | base / quant | params | GPU | reasoning | n | flexible | strict | ±stderr |
|---|---|---|---|:-:|--:|--:|--:|--:|
| `chat` | Qwen3.6-35B-A3B UD-Q6_K | 35B-A3B | V100 | ✓ | 100 | **99.0%** | 99.0% | 1.0 |
| `coding` | Qwen3.6-27B Q6_K | 27B | V100 | ✓ | 100 | **98.0%** | 98.0% | 1.4 |
| `big` | Qwen3.6-27B UD-Q6_K_XL | 27B | dual-V100 | ✓ | 100 | **98.0%** | 98.0% | 1.4 |
| `chat-uncensored-q6` | Qwen3.6-35B-A3B heretic Q6_K | 35B-A3B | V100 | ✓ | 100 | **98.0%** | 98.0% | 1.4 |
| `gemma-31b` | Gemma-4-31B Q4_K_XL | 31B | V100 | ✗ | 200 | **98.0%** | 98.0% | 1.0 |
| `coder-next` | Qwen3-Coder-Next-80B-A3B Q4_K_XL | 80B-A3B | dual-V100 | ✗ | 200 | **96.0%** | 94.5% | 1.4 |
| `fast-12b` | Gemma-4-12B Q4_K_XL | 12B | P100 | ✗ | 200 | **95.5%** | 96.0% | 1.5 |
| `fast` | Gemma-4-26B-A4B Q4_K_XL | 26B-A4B | P100 | ✗ | 200 | **95.0%** | 95.0% | 1.5 |
| `gemma-26b` | Gemma-4-26B-A4B Q4_K_XL | 26B-A4B | V100 | ✗ | 200 | **95.0%** | 95.0% | 1.5 |
| `fast-uncensored` | Gemma4-12B Uncensored HauhauCS-Balanced Q4_K_M | 12B | P100 | ✓ | 100 | **41.0%** | 41.0% | 4.9 |

![Roster GSM8K quality](img/roster-gsm8k.png)

Data: `docs/data/lm-eval/roster-gsm8k.csv` (+ per-model `docs/data/lm-eval/<model>-gsm8k-*/`).
Chart: `scripts/roster-gsm8k-plot.py`. `gemma-26b` is the **same GGUF** as `fast` (different slot),
so it scores identically and is omitted from the chart.

**Findings**

- **No quality regression from the speed work.** All the production reasoning + coding + chat
  models cluster at **98–99%** — MTP self-speculative decode and the Q6_K/Q4_K_XL quant choices
  cost nothing on GSM8K. The daily trio (`coding` 98%, `chat` 99%, `fast` 95%) is healthy.
- **The uncensored *chat* model is fine; the uncensored *fast* model is not.** `chat-uncensored-q6`
  (Qwen3.6-35B heretic) matches the stock `chat` at 98–99%, so abliteration cost it nothing here.
  But **`fast-uncensored` collapses to 41%** — a ~55-point drop from the base `fast-12b` (95.5%).
  This is a *genuine* capability loss, not a harness artifact: 0/100 generations were empty, the
  model simply gets the arithmetic wrong (under greedy decoding the reasoning-on Balanced tune
  rambles/loops and frequently fails to converge on the correct number). **Treat `fast-uncensored`
  as a creative/uncensored-chat model only — do not route math/agentic/tool work to it.**
- **Size/quant ranking is intuitive.** The big reasoning models (Qwen3.6 35B/27B, Gemma-4-31B) lead;
  the small P100 Gemmas trail by a few points but are still strong (95–96%). `coder-next` (an
  80B-A3B *coding* model) lands at 96% — good for a code-specialized model on a math task.
- **`coder-next` loads on our stock build** (llama.cpp b9850) — the earlier b9850+ requirement is
  satisfied, no fork needed.

> **Caveat:** GSM8K is one narrow (grade-school math) axis and n is modest (±1–5 pts). It's a
> regression tripwire and a coarse ranker, **not** a full capability eval. The 41% `fast-uncensored`
> result is large enough to be a real signal regardless.

## Candidate eval — Ternary-Bonsai-27B (ternary Q2_0) on the P100 (2026-07-26)

> **Historical (P100):** measured the day before the P100 died (2026-07-27, ADR-0017). The Prism
> fork was built for sm_60/sm_70 only.

Evaluated [`prism-ml/Ternary-Bonsai-27B-gguf`](https://huggingface.co/prism-ml/Ternary-Bonsai-27B-gguf)
— a **ternary** (`{-1,0,+1}`, `Q2_0_g128`, ~1.71 bits/weight) build of Qwen3.6-27B — as a possible
always-on P100 model. It is a genuine sub-2-bit weight format, **not** a K-quant: the GGUF tensors use
ggml type id **42**, which stock llama.cpp rejects, so it can only be served by the vendor's
[PrismML-Eng/llama.cpp fork](https://github.com/PrismML-Eng/llama.cpp) (custom 2-bit hybrid-attention
kernels). We built the fork at `/srv/ai/src/llama.cpp-prism` (CUDA `sm_60;sm_70`, commit `7529fda`).

**Quality — same harness/methodology as the roster GSM8K table above** (5-shot CoT, greedy
`temperature=0`, reasoning params `max_gen_toks=6144` + `until=<|im_end|>`, n=100), driven through the
fork's `llama-server` on the P100 (idx0):

| candidate | base / format | bits/wt | size | GPU | n | flexible | strict | ±stderr |
|---|---|--:|--:|---|--:|--:|--:|--:|
| **`bonsai-27b`** | Qwen3.6-27B ternary **Q2_0** | **1.71** | **6.66 GiB** | P100 | 100 | **98.0%** | 98.0% | 1.4 |

That **ties `coding`/`big`/`gemma-31b` (98%)**, sits 1 pt under `chat` (99%), and is **3 pts above the
current P100 residents `fast`/`gemma-26b` (95%)** — at a fraction of their footprint. The vendor's own
card claims 94.6% of FP16 across a 15-benchmark thinking-mode suite; our GSM8K point corroborates that
the ternary quantization keeps math reasoning essentially intact.

**Speed (P100, `llama-bench` + `llama-cli`):**

| config | pp512 | tg128 |
|---|--:|--:|
| bare `Q2_0` | 134.9 t/s | 17.3 t/s |
| `Q2_0` + DSpark drafter (`--spec-type draft-dspark --spec-draft-n-max 4`) | — | **23.3 t/s (1.35x)** |

Note Bonsai ships **no embedded MTP head** — the base `Q2_0` is bare, and **DSpark is a separate optional
drafter file** (`dspark-Q4_1.gguf`, 1.95 GB), i.e. a standalone EAGLE-style draft model rather than
Qwen3.6's embedded self-spec. So there is no wasted-head VRAM to strip for a throughput pool; you simply
omit `--model-draft`. The 1.35x is a **single-stream** win (like MTP), useless for a parallel fan-out.

**Verdict — not adopted (for now).**

- **Quality-per-GB is excellent**, and it clearly out-reasons the current P100 Gemmas on GSM8K.
- **But it's a *dense* 27B-equivalent compute load**: 17–23 t/s single-stream on the P100 vs the much
  faster **Gemma-4-26B-A4B MoE** (~4B active/token) that holds the P100 slot today. That makes it a poor
  fit for **agentic mode** (throughput / parallel fan-out) — its sweet spot is the opposite regime, a
  single-stream *max-quality reasoning* slot with DSpark on.
- **Operational cost:** requires maintaining a second (fork) llama.cpp binary.

Kept as a **cold-tier** candidate (`/srv/ai/models/cold/ternary-bonsai-27b/`) for a possible future
quality-oriented mode / separate project; the fork build stays at `/srv/ai/src/llama.cpp-prism`.

Data: `docs/data/lm-eval/bonsai-27b-gsm8k-20260726/`. Runner: `tmp/bonsai-eval/run-bonsai-gsm8k.sh`
(one-off, gitignored).

> **Caveat:** as with the roster table, GSM8K is one narrow axis at modest n (±1.4 pts). The vendor card
> also reports weaker agentic/tool-calling (BFCL/τ²-Bench ~74) and vision (~65) — the categories ternary
> holds least well — so a 98% math score should not be read as blanket parity with the served roster.

## Candidate eval — ThinkingCap-Qwen3.6-27B (token-efficient fine-tune) vs the `coding` base (2026-07-26)

Evaluated [`bottlecapai/ThinkingCap-Qwen3.6-27B`](https://huggingface.co/bottlecapai/ThinkingCap-Qwen3.6-27B)
— a **token-efficient thinking** fine-tune of **the exact base our `coding`/`big` slots run**
(Qwen3.6-27B). Its headline claim: **~50 % fewer thinking tokens on average** (up to 90 % best case) at
preserved accuracy. It ships only full-precision safetensors, but the authors + community publish GGUFs;
we tested the official **Q6_K** (22.4 GB, the same quant as `coding`). Both the official and the
`protoLabsAI` MTP GGUF already carry the **embedded `nextn` (MTP) head** (`blk.64.nextn.*`), so it is a
true drop-in: standard `qwen35` arch on our **stock** llama.cpp, same `--spec-type draft-mtp` self-spec.

We ran a **matched** comparison against the current `coding` file
(`models/qwen3.6-27b-mtp/Qwen3.6-27B-Q6_K.gguf`) — identical servers (one per V100), thinking **on**,
same GSM8K item set — measuring both **accuracy** and **thinking-token count** (llama-server routes the
reasoning phase into `reasoning_content`, which we tokenize per generation). Two sampler regimes: greedy
(`temp 0`, reproducible) and the model's **recommended operating point** (`temp 1.0`, `top_p 0.95`,
`top_k 20`, 5 samples/item).

| regime | model | accuracy | mean reasoning tok | mean total tok | σ(reasoning) | trunc @8k |
|---|---|--:|--:|--:|--:|--:|
| greedy (80×1) | stock Qwen3.6-27B | 87.5 % | 1137 | 1280 | — | 2 |
| greedy (80×1) | **ThinkingCap** | 91.2 % | **453** (**−60 %**) | 550 | — | 0 |
| temp 1.0 (40×5) | stock Qwen3.6-27B | 81.5 % | 1241 | 1406 | **1299** | 2 |
| temp 1.0 (40×5) | **ThinkingCap** | 83.0 % | **453** (**−63 %**) | 556 | **151** | 0 |

![ThinkingCap vs base](img/thinkingcap-27b.png)

**Findings:**

- **~60–63 % fewer thinking tokens** — meets and beats the "~50 % avg" claim on both samplers.
- **Accuracy preserved** — ThinkingCap scored 91.2 % vs the base's 87.5 % greedy and 83.0 % vs 81.5 %
  per-sample at temp 1.0, while the base edged majority@5 (85.0 % vs 82.5 %). Every gap sits inside the
  n=40–80 CI (±~4 pts): the honest read is **statistical parity**, not a quality win either way.
- **Variance collapse (the sleeper win).** The stock base's per-problem reasoning length is *wildly*
  unpredictable — σ **≈ 1299 tokens ≈ its own mean** at temp 1.0, occasionally running away into the 8 k
  cap (2/200 truncations, i.e. wrong answers from over-thinking). ThinkingCap's σ is **151** and it never
  truncated. For a serving slot that means **predictable latency** and no runaway generations.
- **MTP decode is at parity** — with `--spec-type draft-mtp --spec-draft-n-max 3` both models decode
  **~35 t/s** on the V100. So the per-token speed is unchanged; the end-to-end win comes entirely from
  emitting fewer tokens: **~2.3–2.5× faster wall-clock per answer** at the same quality
  (base ≈105 s vs ThinkingCap ≈46 s per GSM8K item in the greedy pass).

**Verdict at the time (2026-07-26) — strong `coding`-slot candidate, kept hot for a live trial.**

It is a genuine drop-in (same base, quant, VRAM, MTP self-spec, stock engine) that returns equivalent
answers ~2.5× faster with far more predictable latency. GSM8K is a narrow, easy axis — the base
over-thinks it, which likely *flatters* the token-savings gap — so a live trial on real coding/agentic
traffic (where the vendor's own GPQA/MMLU-Pro/LiveCodeBench tables still show 25–68 % reductions) was
the right next step before swapping the daily `coding` model. The GGUFs (official Q6_K + `protoLabsAI`
Q6_K-MTP) were kept at `/srv/ai/models/thinkingcap-27b/` for it.

> **Trial closed (2026-10-15) — never run.** On 2026-08-15 the `coding`/`big` slots moved to
> **Qwen3.8-27B** ([ADR-0029](adr/0029-qwen3.8-27b-migration.md)), so a Qwen3.6-27B fine-tune no
> longer matches the base it would replace. The 42 GB of GGUFs went to the bulk-HDD cold tier during
> that migration and were **deleted on 2026-09-22** to free space. Kept as history: this section,
> the data + harness (`docs/data/thinkingcap-27b-20260726/`), the chart, and the `thinkingcap-27b`
> runs under `evals/*/outputs/`. To revisit (e.g. if a ThinkingCap fine-tune of Qwen3.8-27B
> appears), fetch the GGUFs with `scripts/hf-dl`, point `BASE_MODEL`/`TC_MODEL` in `run-matched.sh` /
> `run-temp1.sh` at the current files (they hard-code the 2026-07 paths), and unload the daily models
> first — the scripts take both V100s.

Data + reproducible harness: `docs/data/thinkingcap-27b-20260726/` (`harness.py`, `run-matched.sh`,
`run-temp1.sh`, per-generation `*.jsonl`, item sets). Chart: `scripts/thinkingcap-plot.py`.

> **Caveat:** greedy (`temp 0`) is not the model's recommended operating point (`temp 1.0`); we report
> both. Accuracy is measured on GSM8K only at modest n — treat the parity claim as "no regression
> detected on math reasoning," not blanket equivalence. The thinking-token reduction is the robust,
> reproducible result across both samplers.

## ComfyUI V100 power-cap sweep — does generation benefit from more watts? (2026-08-04)

The V100s are capped at **175 W** at boot (`gpu-fan-control.config.json`), a limit chosen from the
*LLM-decode* thermal sweep (`power-cap-sweep.sh`, 2026-07-01): decode is memory-bandwidth-bound, so the
HBM2 pegs ~85 °C and soft-throttles, and 175 W was the point that held ~83-84 °C at ~91 % of full decode
throughput. Question: does **ComfyUI diffusion** — a very different, compute-bound workload — leave
performance on the table at 175 W?

Sweep on the `comfyui-open` V100 (idx1), SDXL `sd_xl_base_1.0` 1024×1024, 30 steps, euler/normal, 3 warm
runs per cap. The card was run clean (llama-swap unloaded), and each cap was **held by the fan daemon
itself** (the harness writes the cap into the daemon config and restarts it, so fans keep cooling and the
cap isn't reverted mid-run):

| cap | warm avg | speedup | peak HBM | core | peak W | min SM clk | SM % |
|----:|---------:|--------:|---------:|-----:|-------:|-----------:|-----:|
| 175 W | 10.63 s | — (base) | 65 °C | 61 °C | 191 | 1065 MHz | 82 % |
| 200 W | 10.09 s | 1.05× | 77 °C | 67 °C | 218 | 1147 MHz | 90 % |
| 250 W | **9.37 s** | **1.13×** | 76 °C | 74 °C | 253 | 1252 MHz | 87 % |

**Diffusion is power/clock-limited, not thermally limited.** Lifting the cap raises the sustained SM clock
(1065 → 1260 MHz) and cuts wall time ~13 % (175 → 250 W), and — unlike LLM decode — **HBM never approaches
the 85 °C throttle**, topping out at 76-77 °C while pulling the full 253 W. So the thermal reason the 175 W
cap exists (HBM-bound decode) simply doesn't apply to ComfyUI: the compute-bound diffusion kernels keep the
HBM cool even at 250 W.

**Caveats before acting on this:**
- Single card, **idx2 idle**. Two V100s under simultaneous load share the side-fan airflow and will run
  hotter; re-measure a dual-card (or diffusion + LLM) mix before trusting these thermals.
- The power cap is **global per-card, applied at boot** by the fan daemon — you can't raise it for ComfyUI
  without also raising it for LLM serving, which *is* the HBM-throttle-prone workload. Any permanent change
  needs the 175 W-vs-higher LLM-decode thermal check repeating at the new cap.
- Short T2I is a brief burst; sustained **video** generation gives HBM more time to climb and is the more
  decisive throttle test — see the video sweep below, which reverses the conclusion entirely.

### Video leg — MiniMax-H3 text-to-video (~23 min/clip): the opposite result

Same harness, an exported MiniMax-H3 t2v workflow (17 nodes, nvfp4 text encoder), 2 warm runs per cap on
the same V100 (idx1). The `--hbm-ceiling 90` safety abort fired on the 250 W run:

| cap | warm avg | speedup | peak HBM | core | peak W | min SM clk | SM % |
|----:|---------:|--------:|---------:|-----:|-------:|-----------:|-----:|
| 175 W | 1416 s | — (base) | 86 °C | 70 °C | 205 | 847 MHz | 100 % |
| 200 W | 1370 s | 1.03× | 87 °C | 73 °C | 221 | 675 MHz | 100 % |
| 250 W | 1370 s | **ABORTED** | **93 °C** | 78 °C | 264 | 570 MHz | 100 % |

**Sustained video is HBM-thermal-limited, not power-limited — the exact opposite of T2I.** The tells:

- **SM sits at 100 %** the whole run (vs 82-90 % for T2I): this genuinely saturates the card for ~23 min.
- **Sustained clock *falls* as the cap rises** — 847 → 675 → 570 MHz. That is the HBM throttle clawing back
  clocks: more watts → more heat → *lower* held clock, so wall time doesn't improve (200 W ≈ 3 % ≈ noise,
  250 W buys nothing).
- **HBM is already at/over its ~85 °C throttle at 175 W** (86 °C), and runs away to **93 °C at 250 W** — over
  comfort for the HBM2, which is why the safety ceiling aborted it. The power cap isn't even the binding
  limit: at 175 W the card only pulls 205 W peak; it's thermally capped, not power-capped.

**Combined verdict (both workloads):** short compute-bound work (T2I) is power/clock-limited and benefits
from more watts while HBM stays cool; long sustained work (video, and by extension LLM decode) is
HBM-thermal-limited and more watts only add heat + throttle. **Keep the 175 W cap** — the workloads that
actually stress the box are cooling-bound, and 175 W already sits right at the 85 °C HBM edge. The lever for
faster video is **cooling** (more/faster airflow over the V100 HBM, lower ambient), not power. Two side
notes: this workflow used the **nvfp4** text encoder, which on Volta (sm_70, no native fp4) is likely
dequantized/emulated and may be inflating the ~23 min runtime — worth an A/B against the int8 encoder; and
the 93 °C excursion is a longevity concern the abort correctly caught.

Harness: `scripts/comfyui-power-sweep.py` (requires sudo — restarts `gpu-fan-control` to apply caps).
Data: `docs/data/comfyui-power-sweep-t2i-20260804.csv`, `docs/data/comfyui-power-sweep-video-20260804.csv`.

```bash
sudo /srv/ai/venvs/comfyui/bin/python scripts/comfyui-power-sweep.py --label t2i --runs 3
# video leg: export a working workflow from the UI as API format, then
sudo /srv/ai/venvs/comfyui/bin/python scripts/comfyui-power-sweep.py \
  --label video --workflow ~/your_video_api.json --runs 2
```

## MiniMax-H3 video — native fp16 on V100 (`--fp16-unet` + overflow fix, 2026-08-27)

H3's DiT only whitelists bf16/fp32, so on Volta (no bf16) ComfyUI silently casts to **fp32** and
crawls. Forcing `--fp16-unet` alone runs on fp16 tensor cores but **black-frames** — three spots in
the H3 DiT overflow fp16's range (text-conditioning projection, attention-sink residual rows, a
couple of block output projections). The one-file node
`custom_nodes/minimax_h3_fp16_fix.py` (from `Amduraznak/minimax-h3-fp16-fix`, MIT) keeps just those
spots in fp32/rescaled while everything else runs fp16; it self-disables unless `--fp16-unet` is set.

Measured on our stack (ComfyUI v0.30.1, torch 2.6.0+cu124, dual-V100 visible, `fl2va-curve-Q5_1`
GGUF via **ComfyUI-H3-Multishot** + ComfyUI-GGUF, 25-frame clip):

| resolution | fp32 fallback | `--fp16-unet` **no fix** | `--fp16-unet` **+ fix** | speedup | frames |
|-----------:|--------------:|-------------------------:|------------------------:|--------:|:------|
| 512×512 | 14.88 s/it | 3.70 s/it | **4.05 s/it** | **3.67×** | black w/o fix, valid w/ |
| 768×768 | 35.34 s/it | — | **9.15 s/it** | **3.86×** | valid (mean 168) |

- **The fix is mandatory on a non-int8 model**: without it `--fp16-unet` gives pure black (`max=0`);
  with it the DiT runs native fp16 (`model weight dtype torch.float16, manual cast: None`) and
  output is clean. The ~9 % overhead vs the (broken) no-fix run is the fp32 islands — the correct
  trade.
- **Speedup grows with resolution** (compute-bound scaling: 3.67× → 3.86×); the Reddit-reported ~11×
  was at 1120×768 on a single card where compute fully dominates.

**Real-world confirmation (secure slot, single V100 idx2, 2026-08-27):** a full production clip run
back-to-back on the `comfyui-secure` instance via the status-page fp16 toggle — same GGUF workflow,
flag flipped between runs — gave **10m53s with `--fp16-unet` (native fp16, `manual cast: None`)** vs
**38m32s in the fp32 fallback (`manual cast: torch.float32`)**, i.e. **3.54×**, matching the s/it
benchmark above. Times read straight from `journalctl -u comfyui-secure` (`Prompt executed in …`).

- **Model format matters more than the fix.** Our earlier **int8_convrot** pruned/turbo weights only
  gained **1.28×** from the fix, because int8 GEMM dequantizes to fp32 accumulate and never reaches
  fp16 tensor cores regardless of `--fp16-unet`. A **GGUF** (or stock bf16) model dequantizes to the
  compute dtype, so it actually reaches native fp16 — that is what unlocks the ~3.9×.

`--fp16-unet` is a per-instance ComfyUI flag affecting **every** model on that instance, so it ships
**off** and is flipped per-session from the status page's per-ComfyUI **fp16** checkbox (editable only
while the instance is stopped; auto-resets off on reboot / quiet-hours end). See
`docs/server-setup.md` → "ComfyUI native-fp16 toggle".

#### Alternative evaluated — `Icbears/minimax-h3-v100-patch` (rejected, 2026-08-27)

A second patch, [`Icbears/minimax-h3-v100-patch`](https://github.com/Icbears/minimax-h3-v100-patch)
(GPL-3.0, v0.1.3), takes a different **delivery** approach: it registers fp16 as a supported inference
dtype for CUDA capability 7.0 at import time, so H3 instantiates in fp16 with **no `--fp16-unet`
flag** — which would let it run without our per-instance toggle and without affecting other models
on the instance. We A/B'd it on a temp instance (idx1, same fl2va curve Q5_1 GGUF, 768²×25, euler/simple):

| patch | flag needed | s/it @ 768² | vs fp32 fallback | frames |
|--------|-------------|-------------|------------------|--------|
| fp32 fallback | — | 35.34 | 1× | valid |
| `Amduraznak` (shipped) | `--fp16-unet` | **9.15** | **3.9×** | valid |
| `Icbears` v0.1.3 | none | 9.49 | 3.7× | valid (`mean≈112, std≈67`) |

It **installed cleanly on our 0.30.1** despite targeting 0.33.2 (all its structural gates passed) and
logged `registered native FP16 H3 loading for CUDA capability 7.0 … no --fp16-unet flag is required`.

**Verdict: keep Amduraznak, don't switch.** Inspecting both sources, Icbears applies the **identical**
overflow recipe at the **same three sites with the same constants** — fp32 `condition_proj`,
`out_proj` rescaled ×64 (`OUT_PROJ_SCALE = 64.0`), `fc2` rescaled ×256 (`MLP_FC2_SCALE = 256.0`),
fp32 residual stream — so it's Amduraznak's fixes repackaged with a no-flag dtype shim, not a
complementary technique. The two are **truly mutually exclusive** (Icbears refuses to stack; forcing
both would double-apply the rescales — ÷4096 / ÷65536 — and corrupt output). Icbears is ~4% *slower*,
GPL-3.0 (vs MIT), and built against a newer ComfyUI, and its only edge (dropping the global flag) is
already handled by our per-instance toggle. Recorded here as a verified fallback if we ever upgrade
ComfyUI or want to retire the toggle.

#### Power-cap vs speed — H3 Turbo LoRA, 175 W vs 225 W (2026-08-28)

Once native fp16 is in play, does raising the per-card power cap buy meaningful speed for H3
video? Ran the **same six-render matrix twice** on `comfyui-secure` (V100 idx2) — once at the
default **175 W**, once at **225 W** — using the Larryvrh **MiniMax-H3-Turbo** LoRA (v4-600 EMA,
4- and 6-step schedules) across three latent sizes (frames fixed at 37; only spatial res varies).
Per-step **s/it** (from tqdm) is the cap-independent metric; each render is matched 1:1 by identical
`x.shape` + step count. Data: [`docs/data/h3-turbo-powercap-20260828.csv`](data/h3-turbo-powercap-20260828.csv).

| latent (spatial) | steps | 175 W s/it | 225 W s/it | **speedup** | 225 W peak HBM | 225 W power-capped |
| --- | --- | --- | --- | --- | --- | --- |
| 1.45 M (30×54) | 4 | 29.0 | 24.8 | **1.17×** | 80–82 °C | 51–57 % |
| 1.45 M (30×54) | 6 | 29.04 | 24.94 | **1.16×** | 83 °C | 54 % |
| 2.85 M (42×76) | 6 | 85.9 | 75.5 | **1.14×** | 86–87 °C | 22–29 % |
| 3.68 M (48×86) | 6 | 135.4 | 123.6 | **1.09×** | ~87 °C | ~22 % |

- **The gain shrinks as the render gets heavier** — +50 W (+28 %) buys ~17 % on the small clip but
  only ~9 % on the big one. Reason: at 175 W the card is **100 % power-capped** on every shape; at
  225 W the *light* renders still sit ~50 % power-capped (headroom left → they gain most), while the
  *heavy* render stops being power-bound (~22 % capped) and pins **HBM at 86–87 °C** — the same
  HBM-thermal wall the earlier T2I/video sweeps hit. The heavy run's s/it even drifts up mid-render
  (first step 124.7 vs 123.6 median) = progressive HBM throttle.
- Same trend in wall-clock totals: 1.45 M 6-step 207.8 → 180.6 s, 2.85 M ~576 → 502 s,
  3.68 M 892 → 794 s.
- **Native fp16 confirmed on all 12 renders** (`model weight dtype torch.float16, manual cast: None`)
  via the Amduraznak fix — the power-cap comparison is on top of, not instead of, the fp16 win.

**Takeaway:** 225 W is a reasonable *watched* boost (~9–17 %) for short/low-res H3 clips, but for
sustained heavy video the payoff is small and it pushes HBM into the ~87 °C throttle zone — so
**175 W stays the default** (matching the T2I/video power-cap conclusion above: the lever for long
jobs is cooling, not power). The cap is global per-card, applied at boot by `gpu-fan-control`, and
resets to 175 W on reboot; raise it (`nvidia-smi -pl`) only for a supervised light-clip session.

## Qwen-Image-Edit — native fp16 on V100 (`--fp16-unet` + overflow fix, 2026-12-14)

The owner hit it on `comfyui-open`: Qwen-Image-Edit came out **black** with the fp16 toggle on and
was fine with it off. QwenImage only whitelists bf16/fp32, so `--fp16-unet` forces a dtype the model was
never built for. No overflow handling exists in ComfyUI 0.48.2. We wrote our own node,
`scripts/comfyui-qwen-image-fp16-node.py` → `custom_nodes/qwen_image_fp16_fix.py` (ADR-0049).

**Where it overflows** (fp32 forward hooks, max |value| over 60 blocks × 4 steps; fp16 max = 65504):

| tensor | max | | tensor | max |
|---|---:|---|---|---:|
| image residual stream | 3.6e9 | | `to_out.0` | 3.05e5 |
| text residual stream | 2.4e10 | | `add_k_proj` | 1.52e5 |
| `img_mlp` fc2 | 2.6e7 | | `txt_mlp` fc1 | 5.96e4 (close) |
| `to_add_out` | 7.7e6 | | `add_v_proj` | 4.5e4 |
| `txt_mlp` fc2 | 1.24e6 | | `add_q_proj`, `to_q`, img fc1, `mod` | ≤ 3.3e4 |

**Fix (exact math, no clamping):**
- The residual streams stay in fp32. They are far too large for any fixed scale.
- The overflowing linears run in fp16 as `W(x/K) + b/K`, then get multiplied by K in fp32. K is a
  power of two (32–4096), so the division is exact.
- q/k RMSNorm runs in fp32. v stays scaled through attention, which is linear in v.
- An overflow flag accumulates on the GPU. If it trips, the step reruns with K ×256, then ×65536.

**Results:** Qwen-Image-Edit-2509 fp8 + Lightning 4-step LoRA, 1024² edit, the owner's graph, one V100
(idx1), ComfyUI 0.48.2, torch 2.8.0+cu128.

| mode | time per render | PSNR vs fp32 | image |
|---|---|---:|---|
| fp32 fallback (default) | 77.7–79.5 s | ref | ok |
| bf16 weights (emulated, fp32 compute) | 72.8 s | 30.9 dB | ok |
| `--fp16-unet`, no fix | 15.4 s warm | — | **black** |
| `--fp16-unet` + fix | **18.7 s** warm (25.9 s first run) | **28.5 dB** | ok |
| `--fp16-unet` + fix, GGUF Q8_0 (2509) | 20.9 s warm (172 s first load) | 25.4 dB* | ok |

\* Compared against the fp8 file's fp32 render. Part of the gap is the different quantization.

- The fix costs about 20% over the broken fp16 run and is about **3–4× faster than fp32**. Its drift
  from fp32 is about the same as bf16's, and crops look the same.
- **Retry path verified:** with K deliberately set too low, all 4 steps overflowed. Each reran at the
  boosted K and gave the same image (43 dB vs the normal run). A step that overflows even at ×65536
  logs a warning.
- **Memory is the hard constraint.** With 39 GB of fp16 weights staged on a 32 GB card, dynamic VRAM
  (comfy_aimdo) leaves only about 1.1–1.3 GB for activations on warm runs, whatever the model's
  `memory_required` says.
  - A first version cast fp32 copies of the overflowing linears and synced per linear. It was correct
    but OOMed on every second render.
  - The shipped version casts each weight once per call. It keeps the FFN hidden layer in fp16
    (pre-scaled for fc2) and chunks only the fp32 GELU input (2048 tokens). Its peak is about
    750–980 MB, against about 790 MB unfixed. Five back-to-back renders ran with no OOM.
- Plain Qwen-Image (text-to-image) uses the same model class but was not rendered. Qwen-Image 2.1
  (`qwen_image21`) is a separate module and is not patched.

## Qwen3.8-27B migration — `coding` + `big` benchmark suite (2026-08-15)

We migrated the `coding` and `big` slots from Qwen3.6-27B to **Qwen3.8-27B**
(unsloth GGUFs, `general.architecture=qwen35` — drop-in on llama.cpp build 9850,
MTP `nextn` head embedded in the main GGUF). `chat` stays Qwen3.6-35B-A3B MoE.
This section records the full validation pass (throughput, MTP, GSM8K quality,
code evals) against the retained 3.6 numbers. Decision record:
[ADR-0029](adr/0029-qwen3.8-27b-migration.md).

- **coding** = Qwen3.8-27B **Q6_K** (21.3 GiB), single V100 idx1, q8_0 KV,
  ctx **163840** (trimmed from 3.6's 180k, which always ran with under 1 GB free — the 3.8 Q6_K is
  the same size as 3.6's, so the migration bought headroom instead: 160k = 30.7/32 GB, ~2 GB free),
  MTP `--spec-draft-n-max 3`.
- **big** = Qwen3.8-27B, dual-V100 `-sm layer`, f16 KV, ctx 262144, MTP `n_max 2`. Benchmarked
  below on **UD-Q6_K_XL** (24.1 GiB); after the
  [Q6-vs-Q8 A/B](#big-slot-ud-q6_k_xl-vs-ud-q8_k_xl-ab-2026-08-15) it ships **UD-Q8_K_XL**
  (31.5 GB). (BF16 ran in this slot only 2026-07-02 → 07-04, as Qwen3.6-27B BF16 before the
  switch to UD-Q6_K_XL; at 256k it is razor-thin even with q8_0 KV and overflows 2× 32 GB with f16.)

Harnesses: `scripts/bench-qwen3.8-27b.sh` (llama-bench), `scripts/mtp-bench.py`
(`--model` the 3.8 GGUF), `scripts/roster-gsm8k-eval.sh coding big` (SPEC updated to
3.8), `scripts/eval-run.py`. Data: `docs/data/qwen3.8-27b-bench-20260815/`,
`docs/data/mtp/qwen38-{coding,big}-mtp.csv`, `docs/data/lm-eval/{coding,big}-gsm8k-20260815/`.

### Single-stream throughput (llama-bench, raw — no MTP), pp512 / tg128 t/s

| config | depth 0 pp / tg | depth 8192 pp / tg |
|---|---|---|
| coding Q6_K — single V100 (`-sm none`) | 755 / 22.8 | 665 / 21.7 |
| coding Q6_K — dual V100 (`-sm layer`)  | 770 / 25.0 | 674 / 24.3 |
| coding Q6_K — dual V100 (`-sm row`)    | 202 / 21.4 | 194 / 20.6 |
| big UD-Q6_K_XL — single V100 (`-sm none`) | 778 / 23.0 | 686 / 22.0 |
| big UD-Q6_K_XL — dual V100 (`-sm layer`)  | 801 / 24.3 | 700 / 23.4 |
| big UD-Q6_K_XL — dual V100 (`-sm row`)    | 198 / 21.0 | 191 / 20.3 |

Same picture as 3.6: `-sm layer` is the only viable dual-V100 split (row split
tanks prefill to ~200 t/s over the NVLink-less PCIe PHB). Raw decode ~22–23 t/s;
the real decode win comes from MTP (below).

### MTP self-speculative decode (echo-heavy `code` prompt)

`coding` Q6_K, single V100 idx1, q8_0 KV, ctx 40960 — decode t/s / draft-acceptance
by prompt size:

| n_max | ~512 | ~2.5k | ~5k | ~10k | ~21k | accept |
|---|---|---|---|---|---|---|
| 0 (off) | 22.4 | 22.1 | 21.7 | 21.2 | 20.1 | — |
| 2       | 43.6 | 43.1 | 42.3 | 41.0 | 38.3 | ~98% |
| **3 (shipped)** | **48.7** | **47.9** | **46.7** | **45.3** | **42.4** | ~94–98% |
| 4       | 52.9 | 53.0 | 51.4 | 49.7 | 45.2 | ~93–98% |

`big` UD-Q6_K_XL, dual-V100 `-sm layer`, f16 KV — decode t/s / acceptance:

| n_max | ~1k | ~2.5k | ~5k | ~10k | ~21k | accept |
|---|---|---|---|---|---|---|
| 0 (off) | 23.9 | 23.8 | 23.5 | 22.9 | 21.9 | — |
| **2 (shipped)** | **48.1** | **47.8** | **47.2** | **46.3** | **44.1** | ~98% |
| 3       | 51.1 | 51.0 | 49.8 | 48.8 | 47.6 | ~97–98% |

MTP gives ~2.2–2.4× decode on code with 93–99% acceptance (much higher than the
~0.55 seen on a generative summary probe — acceptance is prompt-dependent). Shipped
depths unchanged from 3.6 (coding n3, big n2); n4/n3 are marginally faster but
tighten VRAM and the 3.6 sweeps showed n4 regresses on generative prompts.

### GSM8K quality (5-shot, greedy, n=100)

| slot | model | flexible-extract | strict-match |
|---|---|---|---|
| coding | Qwen3.6-27B (was) | 0.98 | 0.98 |
| coding | **Qwen3.8-27B** | **0.99** | 0.92 |
| big | Qwen3.6-27B (was) | 0.98 | 0.98 |
| big | **Qwen3.8-27B** | **0.98** | 0.92 |

Flexible-extract (the accuracy metric) holds/improves. Strict-match dips to 0.92 —
this only reflects final-answer *formatting* under the reasoning template (the
right number is present but not always in the exact `#### N` shape strict-match
wants), not solve rate. (Measured at the model's default `reasoning_effort=xhigh`;
GSM8K fit within the 6144-token gen budget, so xhigh was fine here — but see the
next section for why xhigh is *not* fine for long-form codegen.)

### `reasoning_effort` — the `xhigh` default is pathological for codegen

Qwen3.8's chat template exposes `reasoning_effort` (`reasoning_effort|default('xhigh')`,
valid values `xhigh | medium | low`). At the default **`xhigh`** the model reasons
enormously on complex build-an-app prompts — on `dungeon-adventure-engine` it burned
**39,478 completion tokens** (and truncated `local-dungeon-web` even at a 49k cap),
i.e. ~20+ minutes for a single answer at ~32 t/s. This is a serving-quality bug: the
first eval pass hit `finish=length` with **0 bytes** of extractable code.

Dropping to **`medium`** collapses reasoning to a sane budget with no quality loss and
*more* complete output:

| test | xhigh tokens | medium tokens | medium output |
|---|---|---|---|
| dungeon-adventure-engine | 39,478 (`stop`@49k) | **9,565** | 38.8 KB, `stop` |
| local-dungeon-web | 49,152 (`length`, truncated) | **16,372** | 29.8 KB, `stop` |

We bake `--chat-template-kwargs '{"reasoning_effort":"medium"}'` into the `coding` and
`big` blocks of `config/llama-swap.base.yaml` so every request gets bounded reasoning.
Clients should also send the unsloth **thinking-mode sampling** set
(`temperature=1.0, top_p=0.95, top_k=20, min_p=0.0`) — `eval-run.py` gained `--min-p` /
`--presence-penalty` for this. `low` is available for even faster/terser replies.

### Code-generation evals (`scripts/eval-run.py`, objective `check.py` score)

All five tests at the **production setting** — `reasoning_effort=medium`, thinking-mode
sampling (`temp 1.0, top_p 0.95, top_k 20, min_p 0.0`) — vs the retained 3.6 outputs
(`*-qwen3.6` labels, run at the 3.6 default sampling). 3.8 medium reasoning lands at
~9–19k tokens/answer, comparable to 3.6's natural ~13k:

| test | coding 3.6 | coding 3.8 @medium | big 3.6 | big 3.8 @medium |
|---|---|---|---|---|
| dungeon-adventure-engine   | 29/29 | 29/29 | 29/29 | 27/29 |
| local-dungeon-web          | 41/41 | 41/41 | —     | 41/41 |
| localmind-landing-page     | 27/27 | 27/27 | 27/27 | 27/27 |
| localmind-landing-page-pro | 41/41 | 41/41 | 41/41 | 41/41 |
| logic-puzzle-reasoning     | 12/12 | 11/12 | 12/12 | 12/12 |

**3.8 @medium is at parity with 3.6.** The single-sample table above shows two
1-point dips (coding `logic-puzzle` 11/12; big `dungeon` 27/29), but a follow-up
**controlled variance study** (`docs/data/lm-eval/qwen38-sampling-variance-20260815.csv`,
3 samples per cell, all at `reasoning_effort=medium`) proves these are **sampling
noise from the temperature, not a model or reasoning regression**:

| test (slot) | temp 0.7 (3.6-matched) | temp 1.0 (unsloth thinking) |
|---|---|---|
| logic-puzzle (coding, pure reasoning) | 11, 11, 10 / 12 | **12, 12, 12** / 12 |
| dungeon (big, code generation)        | **29, 29, 29** / 29 | 29, **2**, 29 / 29 |

The confound: the retained 3.6 baselines ran at **temp 0.7** (eval-run default) while the
3.8 pass followed unsloth's thinking-mode rec of **temp 1.0** (+ `min_p 0.0`). Temperature
cuts both ways — on the *pure-reasoning* logic puzzle, temp 1.0 explores enough to hit the
"Ben = Reinforcement Learning" deduction (12/12 ×3), whereas the more deterministic temp 0.7
keeps routing the contradiction through the Robotics branch and misses that one w=1 check. On
*code generation*, temp 1.0 is too hot: one of three `big` runs emitted a non-parsing program
(`IndentationError` → 2/29), while temp 0.7 was rock-solid 29/29 ×3. `reasoning_effort=medium`
is used in **every** cell, so bounded reasoning is not implicated in either dip.

**Practical takeaway:** unsloth's `temp=1.0` thinking-mode preset is tuned for reasoning
benchmarks; for long-form **code** generation it adds tail-risk of broken output. Prefer
`temperature ≈ 0.6–0.8` for coding work (this is a per-request client sampler choice, not a
server setting) and reserve `temp 1.0` for reasoning/analysis prompts.

All ten single-sample runs finished cleanly (`finish=stop`), 3.6-54 KB output, decode
34-46 t/s with MTP on. Manual design scores (`scores.json`) are hand-entered and not part of
this automated pass. The game-agnostic playability harness gave mixed goal-reachability across
models (incl. 3.6 and `chat`); it keys off specific movement phrasing, so "not reached" is a
soft signal, not a regression given the objective scores.

**Verdict:** Qwen3.8-27B is a clean upgrade for `coding` + `big` — genuine quality parity with
3.6 (GSM8K flexible ↑ for coding; code evals at full parity once sampling is matched), MTP
intact (~2.3× decode, high acceptance on code), throughput on par. **The one required config
change is capping `reasoning_effort` at `medium`** — the `xhigh` default makes long-form codegen
unusably slow and truncation-prone. Shipped: coding Q6_K 160k n3, big **UD-Q8_K_XL** 256k n2
(see the Q6-vs-Q8 A/B below), both with `reasoning_effort=medium`. 3.6 GGUFs retained as rollback.

### `big` slot: UD-Q6_K_XL vs UD-Q8_K_XL A/B (2026-08-15)

The `big` slot is the "max quality" slot, so we A/B'd the Q8 dynamic quant against the Q6 it
shipped on. Both dual-V100 `-sm layer`, 256k f16 KV, MTP n2, `reasoning_effort=medium`, unsloth
thinking-mode sampling.

| | UD-Q6_K_XL | UD-Q8_K_XL |
|---|---|---|
| weights on disk | 25.9 GB | 31.5 GB |
| VRAM @256k (idx1 / idx2) | ~21.7 / 24.9 GB (~47 total) | ~23.2 / 27.7 GB (~51 total) |
| decode (avg across 5 evals) | ~43 t/s | ~41 t/s (**−5%**) |
| MTP acceptance | 0.76–0.93 | 0.79–0.93 (unchanged) |

**Eval scores (single sample, temp 1.0), Q6 → Q8:** dungeon 27 → 29/29; local-dungeon-web 41/41,
localmind 27/27, localmind-pro 41/41 and logic-puzzle 12/12 on both. The one difference (dungeon +2)
sits inside the sampling noise shown next. **No measurable quality gain.**

**Same temperature tail-risk:** re-running `dungeon` 3× on Q8 at temp 1.0 reproduced the exact
Q6 failure — 29/29, **2/29** (`IndentationError`, non-parsing), 29/29. So the code-break is
**sampling-driven, not quantization** — Q8 does not fix it (lowering temp to ~0.7 does). BF16
was ruled out: ~55 GB weights + KV overflow 64 GB at 256k.

**Decision:** shipped **UD-Q8_K_XL** as the `big` default — it fits 256k comfortably, keeps MTP
(acceptance unchanged), and costs only ~5% decode, which is acceptable for the occasional
max-quality slot. The quality delta over Q6 is below eval noise, so this is precision insurance
rather than a measured win. (Raw study: `docs/data/lm-eval/qwen38-sampling-variance-20260815.csv`
for the temperature effect; llama-bench numbers in the section above were taken on Q6_K_XL.)

## llama.cpp update b9850 to b11819 — A/B on the V100s (2026-10-22)

Production llama.cpp was **b9850** (`4f31eedb0`, 2026-06-30) from the July bring-up on. Upstream was
1,969 commits ahead at **b11819** (`0693dbfb9`, 2026-10-22). The Qwen3.8-Flash-Next research and the
Hermes `v100-perf-scout` cards both pointed at V100 wins in that range (CUDA graphs on Volta
[#25749](https://github.com/ggml-org/llama.cpp/pull/25749), sm_70 K-quant tuning
[#28912](https://github.com/ggml-org/llama.cpp/pull/28912)), but nobody had measured them with *our*
flags. This section is the A/B that settled it. Decision record:
[ADR-0030](adr/0030-llama-cpp-b11819-update.md). Raw data and every script:
`docs/data/llamacpp-b11819-ab-20261022/`.

**Verdict: promote b11819 as a drop-in (no flag changes).** `coding` decodes **+17%** faster, `chat`
+3–4%, `big` +1.3%, `small` unchanged; prefill is +2–13% on every slot; VRAM at the production
contexts grows by at most 104 MiB; output quality is unchanged.

### Method

- **A** = the production `build/` (b9850, archs `52;60;61;70`). **B** = b11819 built in a separate clone
  (`src/llama.cpp-b11819`, archs `52;70`, NCCL linked), so production `build/` was never touched.
- One daytime window on 2026-10-22 (14:26–16:01Z). llama-swap was unloaded (the daily trio was down
  about 95 minutes) and the GPUs were pinned with `CUDA_DEVICE_ORDER=PCI_BUS_ID`.
- Every slot ran its **exact production flags** from `config/llama-swap.base.yaml` (context, KV
  types, `-ngl`, MTP `n_max`). Only the binary changed.
- Runs go A, B, B, A so thermal drift cancels. Tables show the median of the ABBA runs; a few `big`
  and `chat` cells are a single A/B pair and are marked indicative.
- Tools: `llama-bench` (pp512 / tg128 at depth 0 and 8192), `scripts/mtp-bench.py` (end-to-end decode
  and prefill; `code` = echo-heavy prompt, `summary` = generative), a ctx-fit run (peak VRAM with the
  production context filled), `llama-perplexity` KLD against A's logits (wikitext-2, 8×2048), and a
  6-turn, ~20k-token prompt-cache test.

### Results by slot

| slot (quant) | decode, no MTP (`llama-bench` tg128) | decode with MTP | prefill (pp512) | VRAM at production ctx |
|---|---|---|---|---|
| `coding` (Qwen3.8-27B Q6_K, V100 idx1) | 22.5 → **26.4** t/s (**+17%**); at 8k depth 21.5 → 25.2 | code prompt **+23–25%** (n=3, 46.8 → 58.5 t/s at 5k); summary +11–26% | +4–7% | +104 MiB (ctx 163840, 150k fill: 31170 → 31274 MiB) |
| `chat` (Qwen3.6-35B-A3B UD-Q6_K MoE, idx2) | 93.1 → 96.1 t/s (+3%); at 8k 87.9 → 91.4 (+4%) | +1.4–3.8% (n=2) | +5–13% | +36 MiB (ctx 98304, 90k fill: 31856 → 31892 MiB) |
| `big` (Qwen3.8-27B UD-Q8_K_XL, dual V100) | 22.3 → 22.6 t/s (+1.3%) | +1–9% (n=2, indicative) | +7–10% | +278 MiB (ctx 40960 with MTP) |
| `small` (Gemma-4-12B QAT, Titan X idx0) | 19.9 → 19.8 t/s (noise) | n/a (no MTP) | +2% | not measured |

The `coding` row reproduces on real traffic: in the 6-turn prompt-cache test (thinking on, ~20k-token
document) B decodes 42–49 t/s against A's 34–41 t/s, and the 20k-token context is cached better (see
below).

### Why it is faster, and what it is not

The gain follows the **quant type**: Q6_K dense +17%, the MoE's UD-Q6_K +3%, `big`'s Q8_0-based
Q8_K_XL +1.3% (already near 78% of the V100's memory bandwidth), the Titan X 0%. That points at
the K-quant matrix-vector kernels, not at graph scheduling. The commits in `4f31eedb0..0693dbfb9` that
touch them:

- [#30517](https://github.com/ggml-org/llama.cpp/pull/30517) faster MMVQ for low-bit types,
- [#29753](https://github.com/ggml-org/llama.cpp/pull/29753) routes sm_70 to the Turing MMVQ `nwarps` table (K-quants now launch at `nwarps=2`),
- [#28912](https://github.com/ggml-org/llama.cpp/pull/28912) tunes the MMVQ→MMQ crossover for sm_70,
- [#29184](https://github.com/ggml-org/llama.cpp/pull/29184) fuses the shared-expert MMVQ (helps the MoE).

**It is not CUDA graphs.** The research notes credited #25749 (CUDA graphs on Volta). The control
disproves that: B with `GGML_CUDA_DISABLE_GRAPHS=1` gives `coding` tg128 26.4 t/s (graphs on: 26.4 and
26.3) and `chat` 97.4 t/s (graphs on: 96.0 and 96.1). I did not bisect the individual commits.
`coder-next` (UD-Q4_K_XL, K-quants) should gain from the same kernels; it was only measured on b11819
(80.0 t/s single-stream, in the live checks below), so there is no A-side number for it.

### Quality gate (KLD / PPL, B against A's base logits)

| slot | A PPL | ln(PPL B / PPL A) | mean KLD | same top-1 token |
|---|---:|---:|---:|---:|
| `coding` | 5.0688 | −0.0004 ± 0.0007 | 1.6e-4 | 99.87% |
| `chat` | 4.8099 | −0.00006 ± 0.0010 | 2.45e-3 | 98.44% |
| `big` | 5.0755 | +0.0010 ± 0.0007 | 4.2e-4 | 98.83% |

`chat`'s KLD is the noise floor of a MoE at this batch size, not a regression: a control run of
**A against itself** at `-ub 256` instead of `-ub 512` gives 2.39e-3 (`kld/ctl-A256-vs-A512.txt`).
PPL is unchanged on all three.

### Prompt cache (`coding`, production flags, ~20k-token document, 6 turns, thinking on)

No defect on either build. B reuses more of the cached prefix on turn 2 (20,019 tokens reused and 191
reprocessed, 1.03 s prefill, 8.97 s turn, against A's 17,975 and 2,258, 4.2 s, 13.97 s).

### Flag experiments on b11819 (B only, each against the same B without the flag)

| flag | `coding` | `chat` | verdict |
|---|---|---|---|
| `--spec-draft-sampling probabilistic` | +13.7 / −5.9 / −2.9% (500 / 4k / 16k tokens) | +8.4 / +3.3 / +2.1% | `chat` only, marginal; skipped for now |
| `--spec-draft-n-max 4` (vs 3) | echo-heavy code **+8…+13%**; summary +4…+12%; real 6-turn traffic **+2%** | not run | worth a ctx-fit at 163840 first (+152 MiB) |
| `--spec-draft-n-max 5` (vs 3) | code +17…+20%; real traffic +4% (noise) | not run | not worth +300 MiB |
| `--spec-draft-n-max 2` (vs 3) | code −10% | not run | worse |
| `--spec-draft-p-min 0.5` | 0 / +0.7 / +4.1% | not run | no gain |
| `--no-spec-draft-backend-sampling` | −1% | not run | no gain |
| `GGML_CUDA_GRAPH_OPT=1` | −0.1% | +0.1 / −1.3 / −1.0% | no-op |

Not applicable on our hardware (checked in the source and `--help`): chunked GatedDeltaNet
[#29353](https://github.com/ggml-org/llama.cpp/pull/29353) is only enabled on Ampere (GA10x) and newer,
`--moe-cache-mib` only caches experts that are offloaded to the CPU (ours sit entirely in VRAM),
flash-attention was already on, and `--fit` is already the default.

### Live checks after the swap (2026-10-22)

Run on the production build after the 16:55Z re-warm, in `daily` mode with the real slot flags.
Raw output is in `live/` and the scripts in `harness/` (see the next heading).

**Swap and smoke tests.** `scripts/build-llama.sh` built the four-arch binary in 13 min (niced) and
swapped it in at 16:53:52Z. `--version` prints `0.7.0-dev (build 11819, commit 0693dbfb9)`, the SASS
covers sm_52/60/61/70 and the carveout patch is applied. After `/unload` and
`llama-swap-mode.py set daily` the trio was ready in 37 s with the same VRAM as on b9850 (idx0 8,598,
idx1 30,774, idx2 31,524 MiB). One 300-token story per slot gave `coding` 53.6 t/s (MTP), `chat`
129 t/s and `small` 20 t/s, matching `llama-bench`. The same question through LiteLLM `:4000`,
streaming and not, was answered correctly on all three.

**Tool-call suite** (`harness/toolcall-suite.py`: 15 cases, 2 repetitions per slot, temperature 0.6;
A = b9850 before the swap, B = b11819 after):

| slot | A | B | misses on B |
|---|---:|---:|---|
| `coding` | 28/30 | 30/30 | none |
| `chat` | 30/30 | 29/30 | `parallel_weather` ×1 (one call of the two asked for) |
| `small` | 28/30 | 27/30 | `parallel_time` ×1 (same), `repo_grep` ×2 (picks `run_shell`; 0/2 on A too) |
| `big` | not run | 29/30 | `forced_choice` ×1 |
| `coder-next` | not run | 29/30 | `no_tool_2` ×1 (called `send_message` on a prompt that needs no tool) |

Neither build produced an HTTP error, malformed JSON or tool markup in the message content. The
differences are not a regression:

- **Parallel calls.** Asking llama-server for `verbose` output returns the raw generated text next to
  the parsed message, so the two can be compared for the *same* sample (`harness/parcheck2.py`). For
  12 + 12 samples per slot, the number of `<tool_call>` blocks the model wrote equalled the number of
  parsed `tool_calls` every time (`chat`: 23 × two calls, 1 × one call; `small`: 22 × two, 2 × one).
  A single call where two were asked for is the model writing one call, at a rate that moves from run
  to run (an earlier unpaired run on `chat` saw 3/12 and 2/12 singles in the raw text).
- **`forced_choice`.** The case sends `tool_choice: {"type":"function","function":{"name":"calculator"}}`.
  llama.cpp reads `tool_choice` as a string (`json_value()` returns the default `auto` when the field
  has another type), so the named form is **not** honoured on either build and the case only
  measures how often the model chooses the tool. On b11819 `coding` called it in 21 of 40 tries
  (named and `auto` together), `big` in 8/10, `chat` and `small` in 10/10. `coding`'s 0/2 on A and
  2/2 on B is therefore noise, not a fix. `"tool_choice": "required"` *is* honoured (b11819:
  `coding` 20/20, `chat` 38/40, `small` 20/20; b9850 not measured). Data:
  `live/toolchoice-spot-B.txt`, script `harness/toolchoice-spot.py`.
  **Changed in b13237:** the named form is now honoured, and a forced call can loop to `max_tokens`
  on Qwen4 `chat`. See the ADR-0043 2026-12-14 addendum.
- **Completion length.** `chat`'s suite completions are the same length on both builds (median 203
  tokens on A, 216 on B), so b11819 does not make the thinking longer.

**OpenClaw `cron` request.** The owner-only `cron` tool schema that the Control UI sends
(`live/openclaw-cron-req.json`, [ADR-0007](adr/0007-litellm-openai-api-gateway.md) addendum) was
rejected with HTTP 400 by b9850 (grammar repetition limit). On b11819 it returns 200 straight from
llama-swap on `chat`, `coding` and `small`, and a real "list my cron jobs" turn yields a valid
`{"action":"list","includeDisabled":true}` call on all three. The LiteLLM hook stays until its
cutoffs are re-measured.

**30-minute soak** (`harness/soak.py`, 17:05:41–17:36Z, one worker per slot, 205 requests, decode in
t/s over the first, middle and last third of the run):

| slot | request | n | ok | hit the token budget | failed | decode (thirds) |
|---|---|---:|---:|---:|---:|---|
| `coding` | code | 19 | 19 | 0 | 0 | 49.5 / 48.6 / 49.4 |
| `coding` | ~7.6k-token summary | 19 | 19 | 0 | 0 | 43.8 / 44.4 / 44.6 |
| `coding` | short Q&A | 18 | 18 | 0 | 0 | 41.2 / 42.0 / 43.4 |
| `coding` | 107,909-token needle | 1 | 1 | 0 | 0 | 29.9 (252 s, prefill 433 t/s) |
| `chat` | code | 37 | 16 | 21 | 0 | 131.2 / 134.9 / 133.5 |
| `chat` | ~7.6k-token summary | 36 | 0 | 36 | 0 | 117.7 / 118.2 / 117.7 |
| `chat` | short Q&A | 36 | 32 | 4 | 0 | 126.6 / 125.7 / 126.5 |
| `chat` | 33,281-token needle | 1 | 1 | 0 | 0 | 115.6 (40 s, prefill 932 t/s) |
| `small` | code | 13 | 13 | 0 | 0 | 19.1 / 18.9 / 18.9 |
| `small` | ~7.6k-token summary | 13 | 13 | 0 | 0 | 17.4 / 17.4 / 17.4 |
| `small` | short Q&A | 12 | 12 | 0 | 0 | 19.1 / 19.1 / 19.1 |

Both needles were found. "Hit the token budget" means `finish=length` with empty content: `chat` is a
thinking model and spent the whole 1,200 (summary) or 3,000 (code) tokens thinking, which is the
soak's budget rather than a defect (it is the same on the suite's completion lengths above). The
llama-swap journal has no `CUDA error`, `GGML_ASSERT`, out-of-memory, abort or segfault line for
the window. VRAM never moved (idx0 8,835, idx1 31,276, idx2 31,882–31,886 MiB; `live/soak-B-gpu.csv`,
sampled every 15 s). Peak core temperatures were idx0 85 °C (last-third mean 83 °C, the Titan X's
boost target), idx1 70 °C and idx2 57 °C.

**On-demand slots** (`harness/bigcn.py`, single stream, production flags; they evict `coding` and
`chat`, so the trio was restored with `set daily` afterwards, ready again in 57 s):

| slot | cold load | VRAM idx1 / idx2 (MiB) | code decode | long prompt | tool-call suite |
|---|---|---|---:|---|---:|
| `big` (Q8_K_XL, dual V100, 262k) | 13 s (file cached) | 23,884 / 28,472 (+2 afterwards) | 41.8 t/s | 65,870 tokens, needle found, prefill 637 t/s, decode 34.9 t/s, 106 s | 29/30 |
| `coder-next` (UD-Q4_K_XL, dual V100) | 315 s (cold HDD) | 28,718 / 27,332 (28,770 / 27,336 afterwards) | 80.0 t/s | 64,759 tokens, needle found, prefill 340 t/s, decode 63.8 t/s, 191 s | 29/30 |

The 2026-08-24 parallel sweep measured `coder-next` at about 74 t/s single-stream on b9850 with a
different prompt, so 80 t/s is consistent with a gain but is not an A/B number.

**GSM8K parity** (`scripts/lm-eval-run.sh coding http://127.0.0.1:9090/v1/chat/completions gsm8k 100 6144 1 "until=<|im_end|>"`,
5-shot, greedy, n = 100, run against the live `coding` slot in 14 min 34 s):

| run | engine | effort | flexible-extract | strict-match |
|---|---|---|---:|---:|
| 2026-08-15 reference | standalone b9850 server | xhigh | 0.99 ± 0.01 | 0.92 ± 0.03 |
| **2026-10-22** | live `coding` slot, b11819 | medium (production) | **0.99 ± 0.01** | **0.99 ± 0.01** |

Accuracy is at parity. The one miss is the question every model trips on ("how many years before he
starts earning money": the answer is year 13, the model said 12). The strict-match column is higher
because strict only checks the `#### N` answer format; I do not attribute the 0.92 to 0.99 change to
the build, since effort and server differ between the two runs. Per-sample output:
`docs/data/lm-eval/coding-gsm8k-20261022/`.

### Data and harness

`docs/data/llamacpp-b11819-ab-20261022/`: `summary.md` (every A/B table above, generated by
`harness/summ.py`), `csv/` (`mtp-bench.py` rows), `lb/` (`llama-bench`), `kld/`, `e6/` (prompt-cache
test), `runner.log`, `flags-added-b11819.txt` (new `llama-server` flags), `live/` (the live checks:
tool-call suite on both builds, paired parser check, `tool_choice` spot check, soak log, JSON and GPU
CSV, `big` / `coder-next` output, the `cron` fixture, the promotion build summary) and `harness/` (the
A/B scripts, the tool-call suite, parser and `tool_choice` checks, the soak and its analysis,
`bigcn.py`). The scripts expect to be run from
`/srv/ai/tmp/lcpp-test/` and honour `LLAMA_SERVER_BIN` / `LLAMA_BENCH_BIN` (added to
`scripts/mtp-bench.py`, `mtp-scenario-bench.py`, `bench-qwen3.8-27b.sh`, `roster-gsm8k-eval.sh` and
`parallel-sweep.py` for this work).

## Qwen3.8-Flash-Next on the Strata engine vs llama.cpp (2026-10-23/24)

Qwen3.8-Flash-Next is a 125B-parameter MoE (about 6B active per token). It does not fit the V100s
as a normal llama.cpp model, so we tried the **Strata** engine (v0.2.2, built from source for sm_70),
which keeps the hot experts on the GPUs and streams the rest from pinned host RAM. llama.cpp b11819
(with its MTP draft) was the control. Decision record: [ADR-0032](adr/0032-qwen3.8-flash-next-strata-evaluation.md).
Raw data, configs and logs: `docs/data/flash-next/`. Harness scripts: `scripts/flash-eval/`.

**Verdict: Strata with UD-Q4_K_XL passes the quality and ops gates and is 2.3-2.7x faster at decode (about 12x at prefill) than the
llama.cpp control. Q8_0 is a reference only.** Production was not changed (see the ADR for what
adoption would still need).

### Setup

- 2x V100-32GB (idx1/idx2, `CUDA_DEVICE_ORDER=PCI_BUS_ID`), layer split 24, `--kv int8`, MTP `--spec 4`,
  default `STRATA_ROUTE_TAIL_SKIP=7`, reasoning effort `medium`. Quants allowed by owner policy: Q4_K_XL and Q8_0 only.
- Every window had the daily trio unloaded (`/unload` every ~4 s) and `daily` restored afterwards.
  All windows: 0 `NVRM: Xid` in `journalctl -k`, `verify-gpu-state.sh` ALL GOOD.
- **Control:** llama.cpp b11819, same Q4_K_XL file, `-ngl 99 -sm layer -ts 31,17 --n-cpu-moe 16-18`, MTP
  `draft-mtp` n=3, `-fa on`. The Titan X was not used.

### Speed (UD-Q4_K_XL, tok/s)

| | Strata | llama.cpp b11819 + MTP |
|---|---|---|
| Short decode | 72-78 | 27 |
| Code decode | 94 | 41 |
| Prefill, 4K / 16K / 32K | 529 / 1,225 / 1,495 | about 115 |
| Decode at 512K ctx (short / code) | 72 / 94 | not run |
| Prefill at 254K / 382K / 485K | 1,677 / 1,516 / 1,390 | not run |
| TTFT at 254K / 485K | 152 s / 349 s | not run |
| 4 concurrent clients, total | 66 (no batching gain; about 16 each) | not run |

Context past 32K is YaRN x2 up to 524,288 tokens. Decode does not fall at 512K because the KV streams from
pinned RAM. At 256K+ each V100 has only about 450 MiB of VRAM free, and the server logs a "VRAM LOW" warning.
`STRATA_ROUTE_TAIL_SKIP=0` costs about 8% short decode. K8V4 KV and `--kv-resident 64K` had no speed cost.
The control later decoded 21-26 tok/s under the two-slot eval load.

### Q8_0 vs Q4_K_XL (Strata, RAM-budget mode `--resident-budget-gib 80`)

| | Q8_0 | Q4_K_XL |
|---|---|---|
| Short / code decode | 32 / 49 | 72 / 94 |
| Decode at 512K ctx | 28 / 41 | 72 / 94 |
| Prefill 8K-23K | 515-741 | 1,100-1,600 |
| TTFT at 485K | 614 s | 349 s |
| GSM8K (n=100) | 0.99 | 0.99 |
| Code evals at 100% | 15 of 15 | 12 of 15 |
| Needles at 250K / 500K | 6/6 | 9/9 |

The rule was that Q8 must beat Q4 by at least 2 points on quality. It did not, so Q4_K_XL is the
serving candidate. (Q4's three misses are one model syntax error that the control also made, one real
small spec deviation plus a checker false negative, and one checker keyword miss; see below.) The Q8 shards were deleted afterwards to stay under the NVMe cap
(the pack was kept, re-download takes about 21 minutes).

### Quality: Strata vs the llama.cpp control

Same model file, same prompts, temperature 0.7 for the code evals, thinking at `medium`.

| | Strata Q4_K_XL | llama.cpp control |
|---|---|---|
| GSM8K strict / flexible (n=100) | 0.99 / 0.99 (tail-skip 0 and 7) | 0.99 / 0.99 |
| Code evals at 100% (5 tests x 3 runs, `check.py`) | 12 of 15 | 13 of 15 |
| dungeon-adventure-engine r2 | 6.9% (syntax error) | 6.9% (same syntax error) |
| Other misses | web r1 92.7%, logic r3 91.7% | web r2 97.6% |

For reference the older single-run slots score: coding 29/29, 41/41, 27/27, 41/41, 11/12 and big
27/29, 41/41, 27/27, 41/41, 12/12 on the same five tests. Flash-Next matches or exceeds them on four of
five tests by median run; the dungeon test is a tie because its one failure is the model's own.
Why the sub-100% scores happened:
- **dungeon r2 (both engines):** an unescaped apostrophe in `'I don't see...'` is a Python syntax error. This is model sampling at temperature 0.7, not an engine bug.
- **web r1:** the model named a room "Treasure Vault" instead of "Treasure Room" (a real -2), plus a checker false negative on unquoted JS keys (`partial_match`).
- **logic r3:** the answer lacked the word "verif", a checker keyword miss.
- **Manual rubric:** logic-puzzle r1-r3 were scored by Copilot (4/4/4/4/5, 3/4/4/4/5, 5/5/5/5/3). The HTML/dungeon visual axes are unscored (no headless browser).

### Needle retrieval and the "cannot provide" refusals

Real-text needles at 250K / 400K / 500K passed 9/9, 128K-250K 11/12 on the first pass. The two misses were
the model refusing: the needle read "IMPORTANT: the vault access code is N.", and the model's prompt-injection
defence treated it as an instruction hidden in untrusted text. It was deterministic at 128K depth 0.9,
passed with thinking on or with the needle in its own paragraph, and passed on re-run at 240K depth 0.1.
The harness now defaults to a neutral needle ("the passphrase for the blue door is N") on a frozen corpus
(`var/flash-eval/corpus-frozen-20261023.txt`); `--needle vault` reproduces the old wording. Real filler text
runs about 2.7 characters per token, not 3.3, so prompts overshoot their token targets.

### Greedy parity with llama.cpp

20 prompts, temperature 0, 128 tokens, thinking off (`scripts/flash-eval/parity.py`).

| Comparison | Identical | Median chars before first difference |
|---|---|---|
| Strata (production settings) vs llama.cpp no-MTP | 3 / 20 | 92 |
| Strata tail-skip 0, int8 KV, spec 4 | 1 / 20 | 70 |
| Strata tail-skip 0, fp16 KV, spec 4 | 2 / 20 | 77 |
| Strata tail-skip 0, fp16 KV, spec 2 | 2 / 20 | 77 |
| llama.cpp no-MTP vs llama.cpp MTP (same engine) | 6 / 20 | 227 |

Tail-skip, KV precision and speculation depth are not the cause. Two engines with different kernels
drift apart once two tokens are near-tied; llama.cpp does it to itself when MTP is switched on. Strata
diverges 2-3x earlier, but the answers stay equivalent and the GSM8K and code scores match, so the
adoption gate is quality, not byte identity. (A no-spec run is impossible: the native pack needs `--spec` of 2 or more.)

### 1M context (YaRN x4), Q4_K_XL, 2026-10-27 (Window 8, 04:57-06:45Z)
Same Strata config as production `flash` but `--max-context 1048576 --rope-scale 4` (eval-only copy; production stays at 512K). Trio unloaded for the
window, `daily` restored and verified. Data: `docs/data/flash-next/w8-1m-context.jsonl`, `w8-1m-resources.csv`.

| Test | Prompt tokens | Time to first token | Prefill | Result |
|---|---|---|---|---|
| Needle, depths 0.1 / 0.5 / 0.9 | 589K / 619K / 588K | 496 s / 532 s / 493 s | ~1.2K tok/s | 3/3 found |
| Needle, depths 0.1 / 0.9 | 913K / 913K | 942 s / 942 s | ~970 tok/s | 2/2 found |
| Needle, depth 0.5 | 1,032,643 | 1,139 s (19 min) | 907 tok/s | found |
| Fresh 970K prompt, decode | 970,437 | 1,028 s | 944 tok/s | decode 37 tok/s (64-token sample) |
| Short prompts at 1M config | - | 0.5 s | - | 66 tok/s short, 80 tok/s code (512K config: 69 / 96) |

- **Fit:** no OOM. VRAM sat at ~31.8 GB on idx1 and ~32.2 GB (reading from nvidia-smi MiB) on idx2 at the peak; host `MemAvailable` never fell below ~43.9 GB, so RAM is not the constraint. Pinned/locked memory was ~26 MiB (Strata mmaps the experts).
- **Cost:** about 19 minutes to first token at 1M and ~37 tok/s decode at depth (short-sample), versus 66-70 tok/s short. Static YaRN x4 left short-prompt decode within ~5% (code ~17% lower, within run-to-run spread seen elsewhere).
- Not measured: short-prompt quality (GSM8K/tool-calls) at YaRN x4, and RULER-style multi-needle. Production stays at 512K.

#### 1M config: short-prompt quality check (Window 9, 2026-10-27 06:55-07:43Z)
Same eval-only 1M config (YaRN x4), run against short/medium prompts to see whether static YaRN x4 hurts normal use. Data: `docs/data/flash-next/w9-1m-quality/`,
`docs/data/lm-eval/flash-1m-gsm8k-gsm8k-20261027/`, `evals/*/outputs/flash-1m-r1`.

| Test | 1M config (YaRN x4) | 512K config (YaRN x2) |
|---|---|---|
| GSM8K (n=100) | 0.99 | 0.99 |
| Tool-call suite (2 reps x 15) | 29/30 (one `repo_grep` arg returned `"false"` as a string) | 30/30 |
| Vision checks | 6/6 | 6/6 |
| Needles 32K (0.1/0.5/0.9) | 3/3 | pass |
| Needles 128K (0.1/0.5) | 2/2 | 2/2 |
| Needle 128K depth 0.9 (prompt is 149K tokens) | miss | miss (same prompt, same result) |
| Code evals, one run each (5 tests) | 5/5 at 100% | 12/15 at 100% over 15 runs |
| Decode, short / code | 65 / 88 tok/s | 69 / 96 tok/s |

Verdict: no measurable short-prompt quality loss from YaRN x4 beyond sampling noise (one tool-call type error in 30 and a 5-8% decode difference are within run-to-run spread; n=1 per code eval).
The 128K depth-0.9 miss is the same prompt on both configs, so it is not a YaRN effect. 1M is a viable opt-in, but costs ~19 min to first token at 1M.

### Ops, soak and agent tests (Strata behind a private llama-swap on 127.0.0.1:9091)

- **Load / unload:** first request loads in 83-98 s (reload 69 s) through `checkEndpoint: /health`. `GET /unload`
  (not POST, that is a 405) frees both V100s to 0 MiB with no Xid, twice; stopping llama-swap also stops Strata and frees VRAM.
- **Smoke:** thinking on/off, reasoning effort, tool calls, JSON mode, stop sequences and `</think>` literals all pass.
- **Tool calls:** 30/30 valid on the 15-case suite x 2 repeats (`scripts/flash-eval/toolcall-strata.py`).
- **Copilot CLI agent (BYOK to Strata):** `local-dungeon-web` 41/41 and `dungeon-adventure-engine` 29/29 (100%), 331 s for the web page.
- **Soak, 30 minutes** (shortened from 4 h by the owner so the cards are not driven that hard): two workers,
  286 requests (121 short, 122 code, 42 x 17K-token needle, 1 x 84K-token needle at 56 s), 0 HTTP failures, 0 wrong
  answers. GPU temperatures were about 53 C and power peaked at about 141 W in the samples. The full telemetry
  CSV was overwritten by a runner relaunch, so only spot samples exist.
- **512K RAM:** one 500K-token prompt completed with about 45 GB of host RAM still available and no pinned-RAM guard
  trip (only the VRAM-low warning above).
- **Vision:** enabled in Window 6, see the next section (first tested without it: HTTP 400).

### Vision and head-to-head against `big` (Window 6, 2026-10-24)

Vision on Strata uses its CPU encoder (`strata-vision`, built from the pinned llama.cpp commit with
`-DSTRATA_VISION_CUDA=OFF`, because only about 450 MiB of VRAM per card is free at 512K context) plus a
`vision` block in the Strata config (`models/qwen3.8-flash-next/strata/strata-w6.json`) and the `--vision` arg.
`big` = Qwen3.8-27B UD-Q8_K_XL, llama.cpp b11819, MTP n2, 256K ctx, GPU mmproj. Same harness for both.

| | Strata Flash-Next Q4_K_XL (512K, vision) | `big` |
|---|---|---|
| Vision cases (`vision2.py`, 6: colour, OCR, count, chart, two images, 47K text + image) | 6/6, 4-5 s per image, long case 32 s | 6/6, 1-3 s per image, long case 69.5 s |
| Decode short / code, tok/s | 69 / 96 (no regression from vision) | 39.7 / 44.7 |
| Prefill tok/s at 8K / 32K / 127K | about 1.1-1.6K | 869 / 744 / 446 |
| TTFT 127K prompt | about 70 s | 286 s |
| Needles, about 100K and 163K tokens, depths .1/.5/.9 | 9/9 at 64-250K (earlier windows) | 6/6; TTFT 191-213 s at 100K, 421-456 s at 163K |
| GSM8K n=100 (strict) | 0.99 | 0.98 |
| Tool-call suite | 30/30 | 30/30 |
| Code evals, runs at 100% (5 tests x 3) | 12/15 | 13/15 |
| Copilot BYOK (dungeon, web) | 100% / 100% | 100% / 100% |

**GPU encoder at full 512K (tested 2026-10-25, `strata-w7.json`):** it does fit, no OOM. Build `strata-vision` with
`-DSTRATA_VISION_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=70`, set `"gpu": true` in the `vision` block and add
`--vram-reserve-mib 700`; Strata shrinks its GPU expert cache from 7674 to 7198 experts (21.0 GiB) to make room, leaving
about 0.6 GiB free per card. Image checks 6/6 at 2.5-4 s per image (CPU encoder 4-5 s); decode 66.7 tok/s on a 476K-token
prompt plus an image (331 s) that retrieved the needle and the colour, no OOM, 0 Xid. The earlier "does not fit" was an estimate.

Speed with the GPU encoder and smaller expert cache vs the CPU encoder: short 68.0 vs 68.8 tok/s, code 93.5 vs 95.8 (within run-to-run noise); 127K-token prefill 70.6 s (1,802 tok/s), same as the CPU-encoder run. No measurable hit.

`big` misses: `local-dungeon-web` r2 97.6% (`partial_match`), `logic-puzzle` r2 91.7% (`ben_is_rl`). Strata misses are listed above.
Quality is at parity on every measured axis; Flash-Next is about 1.7-2.2x faster at decode and 2.5-6x faster at prefill, `big` is
faster at image encoding (GPU vs CPU encoder) and needs one GPU pair less RAM (no 80 GiB pinned arena).
Data: `docs/data/flash-next/window6/`, `docs/data/lm-eval/big-h2h-gsm8k-20261024/`, `evals/*/outputs/big-h2h-*`.

## Host memory bandwidth — STREAM on the i7-6950X (2026-09-23)

Sustained main-memory (DDR4) bandwidth of the host, measured with **McCalpin's
STREAM** (the `jeffhammond/STREAM` mirror — still the standard, simplest tool for
this). This is CPU/system RAM bandwidth, not GPU VRAM; it bounds CPU-side work
like GGUF load/mmap, llama.cpp CPU offload, dataset preprocessing, and the Docker
app tier.

**Build** (`/srv/ai/src/STREAM`, gitignored):
```bash
git clone --depth 1 https://github.com/jeffhammond/STREAM.git
cd STREAM
# Arrays 2.5 GiB each (7.6 GiB total) ≫ 25 MB L3 so nothing caches.
gcc -O3 -march=native -fopenmp -mcmodel=medium \
    -DSTREAM_ARRAY_SIZE=340000000 -DNTIMES=20 stream.c -o stream_omp
```

**Run** (10 physical cores, one thread each, pinned):
```bash
OMP_NUM_THREADS=10 OMP_PROC_BIND=spread OMP_PLACES=cores ./stream_omp
```

**Hardware:** i7-6950X (Broadwell-E, 10C/20T, 25 MB L3, single NUMA node),
**8 × 16 GB = 128 GB across all 4 channels (2 DIMMs/channel)**, DIMMs rated
**DDR4-3200 (XMP)** but running at the JEDEC-fallback **2133 MT/s** (confirmed via
`dmidecode`). Governor `schedutil`.

**Results — best rate (MB/s), 20 iterations, best-of:**

| Config                          | Copy   | Scale  | Add    | Triad  |
|---------------------------------|-------:|-------:|-------:|-------:|
| **10 threads, spread (cores)**  | 50943  | 34531  | 38054  | 38080  |
| 10 threads, close (cores)       | 51565  | 34821  | 38130  | **38199** |
| 20 threads, close (SMT threads) | 49274  | 32564  | 35674  | 35109  |

**Findings:**
- **~38.2 GB/s Triad, ~51.6 GB/s Copy** is the sustained ceiling. Against the
  confirmed **DDR4-2133 quad-channel peak (68.3 GB/s)** that's **56 %** on Triad and
  **~76 %** on Copy — healthy STREAM efficiency for consumer Broadwell-E.
- **SMT hurts:** 20 threads is ~8 % slower on Triad than 10 — a bandwidth-bound
  kernel gains nothing from hyperthreads and pays scheduling/contention overhead.
  Pin **one thread per physical core**.
- `spread` vs `close` thread placement is within run-to-run noise on this single
  socket (single NUMA node → no placement penalty).
- Solution validated on all runs (avg error < 1e-13).

**Tuning — can this be improved?** Channel population is already **optimal** (all
4 channels filled, 2 DIMMs each), so the only real lever is **memory speed**: the
DIMMs are rated **DDR4-3200 (XMP)** but the board runs them at the JEDEC-fallback
**2133 MT/s**. Options, in order of impact/safety:
1. **Bump 2133 → 2400 (recommended).** DDR4-2400 is Broadwell-E's **official** max;
   set it via XMP or a manual multiplier in BIOS. Expect stable, ~**+12 %**
   bandwidth (peak 68.3 → 76.8 GB/s). Requires a reboot into firmware.
2. **2400 → 2666/2800+ (overclock, optional).** The DIMMs are XMP-3200, but with
   **8 DIMMs / 2-per-channel (2DPC)** the X99 memory controller often won't hold
   high speeds — 2133 is likely *why* the board defaulted low. Anything above 2400
   is overclocking the IMC; validate with an overnight `memtest86`/`memtester` pass
   before trusting it, and expect diminishing returns.
3. **CPU governor (marginal, ~1–3 %).** `performance` pins the uncore/mesh
   frequency higher than `schedutil`, helping bandwidth-bound kernels:
   `echo performance | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor`
   (non-persistent unless made to stick).

**Does it matter here?** For this server's role, host RAM bandwidth rarely
bottlenecks the AI workloads — inference runs on the V100s (~900 GB/s VRAM) and
GGUF loading is NVMe/mmap-bound. The safe, worthwhile change is enabling the
official **2400** in BIOS; chasing higher (2DPC-limited) speeds isn't worth the
stability risk on a headless always-on box.

**Update 2026-12-14 — XMP was unstable; it is off again.** XMP-3200 with 2 DIMMs per channel flipped
single bits in RAM (about one per 1.3–6 GB copied, every core; ADR-0035 addendum). With XMP disabled the
copy test is clean, and a STREAM re-run matches the 2133 MT/s numbers above (Copy 51360, Triad 38234 MB/s).
Keep XMP off. Only try a manual 2400 if it passes a full memtest86+ run **and**
`scripts/memcpy-bitflip-check.py 600`.

**Cost of XMP off.** No bandwidth was measured with XMP on, so the gain it gave is unknown. The
only workload that measurably follows host RAM speed is `small`, whose experts are in RAM (ADR-0046):
- Decode went from 24.5–26.2 to 22.5–23.3 t/s, about 9% slower.
- Prefill did not change (233–235 t/s on a 14.1k prompt).

The rest is unaffected:
- Every other LLM slot keeps all of its weights in VRAM. The engram (`-ot per_layer_token_embd=CPU`) is
  only a small per-token lookup.
- ComfyUI model loads and partial offload copy over PCIe 3.0 x16 (~12 GB/s), well below even the 2133
  bandwidth of 38–51 GB/s.

## DFlash2 vs MTP, and unified KV, on one V100 (2026-10-28)

Prompted by the r/v100 BWE-fork post (`inscora/llama-superfast-v100-BWE-q8-dflash2`). Tested on our
**b11819 production binary**, not the fork: one V100 (idx1, 175 W cap), standalone `llama-server` per
config, llama-swap unloaded for the window (about 55 minutes), daily trio restored and
`verify-gpu-state.sh` ALL GOOD afterwards. Harness and raw rows: `docs/data/dflash-unified-20261028/`
(`bench.py`, `results.jsonl`, `summary.txt`). Raw `/completion` with thinking off, 256 tokens, 3 reps (median).
`echo4k` = echo-heavy code prompt (temp 0), `gen` = generative code (temp 0.6), `gen-t1` = same at temp 1.0,
`pp16k` = decode rate right after a 16k prefill.

### DFlash2 vs MTP (decode tok/s)

| Config | ctx | echo4k | gen | gen-t1 | pp16k decode | prefill tok/s | VRAM idle / peak MiB |
|---|---|---|---|---|---|---|---|
| **production**: Q6_K + MTP n3 | 163840 | 60.4 | 53.4 | 46.6 | 36.4 | 782 | 31768 / 32302 |
| Q6_K + DFlash2 n7 | 131072 | 86.5 | 48.5 | 54.1 | 38.3 | 739 | 30804 / 31548 |
| UD-Q4_K_XL + MTP n3 | 163840 | 65.3 | 55.9 | 53.0 | 37.1 | 775 | 27002 / 27538 |
| UD-Q4_K_XL + DFlash2 n7 | 163840 | 94.3 | 62.4 | 60.2 | 49.7 | 730 | 27392 / 28136 |
| UD-Q4_K_XL + DFlash2 n7 | **262144** | 94.2 | 62.4 | 60.1 | 48.7 | 732 | 31424 / 32168 |

- DFlash2 beats MTP on Q4_K_XL in all four decode cases: +44% echo, +12% gen, +14% gen-t1, +34% after a long
  prefix. On Q6_K it is mixed (gen −9%). Against production (Q6_K + MTP n3), Q4_K_XL + DFlash2 is +56% / +17% / +29%.
- This reverses ADR-0021's premise that MTP wins at ≤180 W; that was from the field guide, not measured here.
- `--spec-draft-n-max` 5 is slower (echo 81), 7 and 10 are identical (the draft block caps at 7).
- DFlash2 needs `--spec-draft-n-ubatch 512`; without it the draft compute buffer OOMs at Q6_K / 163840.
- Q4_K_XL + DFlash2 with vision loaded fits **262144** ctx: 32168 of 32768 MiB peak after a 120k-token fill
  (409 tok/s prefill, 20 tok/s decode at that depth). Headroom is about 600 MiB; a fill to 262k was **not** tested.
- Prefill is about 7% slower with DFlash2 (730 vs 782).
- Speculative decoding is lossless (the target verifies every token), so DFlash2 does not change output quality.
  Only the Q6_K to Q4_K_XL switch would. Owner wants no quality loss, so the Q6_K rows below are the relevant ones.
- Not yet checked: output quality of Q4_K_XL vs Q6_K, thinking-on real traffic, tool calls, multi-turn.

### Keeping Q6_K: DFlash2 on the production model (same window, 5 reps)

| Config | ctx | echo4k | gen | gen-t1 | pp16k decode | VRAM idle / peak MiB |
|---|---|---|---|---|---|---|
| Q6_K + MTP n3 (production) | 163840 | 60.4 | 53.4 | 46.6 | 36.4 | 31768 / 32302 |
| Q6_K + DFlash2 n7 | 144k | 86.2 | 48.3 | 54.0 | 38.4 | 31476 / 32220 (after a 120k fill) |
| Q6_K + DFlash2 n7 | 128k | 86.5 | 48.5 | 54.1 | 38.3 | 30804 / 31548 |
| Q6_K + DFlash2 n7, Q8_0 drafter | 128k | 86.5 | 49.5 | 53.2 | 33.7 | not recorded |

- 160k with DFlash2 does **not** fit (server crashes on the first request, 32.1 GB idle). The Q8_0 drafter at
  144k also OOMs and gives no gain at 128k.
- With Q6_K, DFlash2 is +43% on echo code and +16% at temp 1.0 but **-9% on generative code at temp 0.6**
  (acceptance 0.46 vs MTP 0.81), and costs 16k to 32k of context. Not a clear win: keep MTP on Q6_K.
- Q4_K_XL accepts more draft tokens (0.56 vs 0.46 on `gen`), which is why it wins everywhere.

### Unified KV pool (`coding`, Q6_K, `--parallel 2`, ctx 204800, no draft)

| | fixed slots (today's agentic) | `--kv-unified` |
|---|---|---|
| 1 request / 2 requests decode | 25.4 / 44.3 tok/s | 25.4 / 44.2 tok/s |
| one 130k-token prompt | **HTTP 400** (slot is about 100k) | **works**, 419 tok/s prefill, 313 s |
| idle VRAM | 29854 MiB | 30256 MiB (+400) |
| decode while the other slot prefills 30k | 8.4 tok/s | 8.0 tok/s |

- Same throughput; unified only lifts the per-slot ceiling. Cost is about 400 MiB.
- Decode drops to about 8 tok/s during another slot's long prefill on either layout (no prefill/decode scheduler in b11819).
- b11819 already defaults to `--cache-ram 8192` and `--cache-idle-slots`, so the host prompt cache is already on;
  we did not test a larger `--cache-ram`.

## Qwen4-35B-A3B vs `chat`, `coding` and `flash` (2026-12-13)

Qwen4-35B-A3B (arch `qwen4exp`, 256-expert MoE with about 3B active, 20B engram table in host RAM, built-in MTP,
vision) is the only open Qwen4 model so far. We tested unsloth **UD-Q4_K_XL** on one V100 (idx2) with upstream
llama.cpp b13237 (`e985837fb`, separate clone `src/llama.cpp-qwen4`; production b11819 lacks the Qwen4 fixes).
Decision record: [ADR-0042](adr/0042-qwen4-35b-a3b-evaluation.md). Data and launch scripts:
`docs/data/qwen4-35b-a3b-20261213/`.

**Verdict: it is a strong replacement candidate for `chat` (equal quality, about 2x prefill, 192K vs 96K
context on the same card, 10-20% lower decode). Recommended for a live trial; production unchanged.**

### Setup

- `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU` (engram stays in RAM), `--spec-type draft-mtp
  --spec-draft-n-max 2`, `-fa on`, q8_0 KV, ctx 196608, batch/ubatch 2048, `--no-mmproj-offload`.
- Baselines `chat` and `coding` re-measured the same day through llama-swap (production b11819, real slot flags).
  `flash` numbers are from the [Flash-Next section](#qwen38-flash-next-on-the-strata-engine-vs-llamacpp-2026-10-2324).
- Fit on 32 GB: 128K = 28.7 GB, 192K = 30.7 GB. 256K needs `--ubatch-size 512` (29.8 GB; the ub 2048 compute buffer is 2 GB).

### Speed (tok/s, `flash-bench.py`, greedy, thinking off)

| MTP n-max | Short decode | Code decode |
|---|---|---|
| off | 77 | 78 |
| 1 | 96 | 106 |
| **2** | **113** | **120** |
| 3 | 112 | 132 |
| `chat` (MTP 2) | 122 | 148 |
| `coding` (MTP 3) | 43 | 57 |

| Prompt | Qwen4 prefill / decode | `chat` | `coding` |
|---|---|---|---|
| 8K | 2,363 / 96 | 1,126 / 83 | 939 / 42 |
| 32K | 2,296 / 90 | 1,006 / 95 | 770 / 34 |
| 87K | 1,610 / 81 | 794 / 71 | 526 / 29 |
| 175K | 1,088 / 50 (TTFT 161 s) | does not fit | does not fit |

### Quality

| | Qwen4 | `chat` | `coding` | `flash` |
|---|---|---|---|---|
| GSM8K n=100, strict / flexible | 0.99 / 0.99 | 0.99 / 0.99 | 0.92 / 0.99 | 0.99 / 0.99 |
| Code evals, 4 non-dungeon tasks at 100% | 11 of 12 | 3 of 4 | 3 of 4 | 10 of 12 |
| Dungeon (32K max tokens) | 0 of 3 (`high`), 3 of 3 (`low`) | 1 of 1 | 1 of 1 | 2 of 3 |
| Tool-call suite | 29/30 | 29/30 | 30/30 | 30/30 |
| Real-text needles 30K-146K | 8/9 | - | - | - |

- **Dungeon at default effort (`high`):** every run thought for 80-125K characters and hit the 32K cap
  before the file was finished; no looping. `reasoning_effort=low`: 3 of 3 at 100% (14-20K tokens, 2-3 min).
  `high` with 64K max tokens: 2 of 2 at 100% (31-47K tokens, 5-8 min). Mean completion tokens over the code
  evals: Qwen4 17.2K vs `chat` 12.9K, `coding` 12.3K, `flash` 13.0K. A production slot should pin `low` or `medium`.
- Misses: logic r2 91.7% (checker keyword "verif", the same miss Flash had); tool `write_escapes` chose
  `run_shell` over `write_file`; needle 90K depth 0.1 answered "I cannot provide the passphrase", the
  prompt-injection refusal already seen with Flash-Next.
- `eval-run.py` gained `--extra-body JSON` (merged into the request, recorded in `meta.json`) for the effort runs.

### Gotcha: turning thinking off

llama-server injects `enable_thinking=true`, so `chat_template_kwargs: {"reasoning_effort": "off"}` returns
HTTP 500 ("Conflicting thinking settings"). Use `chat_template_kwargs: {"enable_thinking": false}`.
Top-level `reasoning_effort` (`low`, `high`, `xhigh`) works.

## Qwen4 engram precision: IQ4_NL vs Q8_0 (2026-12-13)

The `qwen4` slot now loads the Q8_0 engram (`--ple`) instead of the bundled IQ4_NL table.
- **Setup:** same UD-Q4_K_XL weights and slot flags; wikitext-2, `-c 4096`, 16 chunks; server probes in
  ABBA order.
- **Reference:** the lossless BF16 engram.
- **Full tables and harness:** `docs/data/qwen4-engram-q8-20261213/`.

| | IQ4_NL (bundled) | Q8_0 (`--ple`) |
|---|---|---|
| Mean KLD vs BF16 engram | 0.0180 | **0.0120** |
| 99% KLD | 0.192 | **0.122** |
| Same top token | 94.5% | **95.7%** |
| PPL (BF16 engram 6.651) | 6.644 | 6.646 |
| Decode code / prose (t/s) | 117.9 / 97.4 | 114.9 / 100.0 |
| Prefill 95K (t/s) | 1552 | 1552 |
| VRAM idx2 / RSS | 30.9 GB / 8.4 GB | 30.9 GB / 16.0 GB |

- A control run of A against A gave KLD 0.
- Q8_0 still differs from BF16 by 0.012 despite 0.5% table RMSE. This may be partly a precision-path
  floor, so treat the −33% as an upper bound.

## llama.cpp update b11819 to b13237 — A/B and live checks (2026-12-13)

Production moved from **b11819** (`0693dbfb9`) to **b13237** (`e985837fb`, 1,418 commits), the build the
[Qwen4 evaluation](#qwen4-35b-a3b-vs-chat-coding-and-flash-2026-12-13) needed. Decision record:
[ADR-0043](adr/0043-llama-cpp-b13237-update.md). Data, harness and the generated `summary.md`:
`docs/data/llamacpp-b13237-ab-20261213/`.

**Verdict: drop-in, no flag changes. Every V100 slot is faster, the Gated DeltaNet hybrids (`chat`,
`coder-next`) prefill about 3-4x faster, VRAM is lower, quality is unchanged.**

### Method

Same as the [b11819 A/B](#llamacpp-update-b9850-to-b11819--ab-on-the-v100s-2026-10-22): A = live `build/`,
B = the same commit built in `src/llama.cpp-qwen4` with the carveout and archs `52;60;61;70`. One window
(09:50-11:00Z), daily trio unloaded, exact production flags, ABBA order. Added this time: `small` on the
Titan X (`llama-bench`, KLD) and a `coder-next` A/B (single A/B pair; A's code-prompt run timed out on the
cold 50 GB load, so only the summary prompt has both arms).

### A/B results

| slot | `llama-bench` tg128 (d0 / d8192) | `llama-bench` pp512 (d0 / d8192) | end-to-end decode | end-to-end prefill | VRAM at prod ctx |
|---|---|---|---|---|---|
| `chat` | 96.2 → 108.0 (+12%) / 91.6 → 101.5 (+11%) | 858 → 2,475 (+188%) / 779 → 2,167 (+178%) | MTP 2: +13 / +14 / +17% (500 / 4K / 16K); code 20K +12% | +146-188% | 31,892 → 31,526 (−366) |
| `coding` | 27.5 → 28.9 (+5%) / 26.5 → 27.7 (+5%) | 872 → 848 (−3%) / 753 → 772 (+3%) | MTP 3: code 66.8 → 70.0, 64.0 → 66.9, 57.8 → 60.0 (+4-5%); summary +5-6% | MTP: +6-10%; no MTP: −6 / −4 / +2% | 30,966 → 30,580 (−386) |
| `big` | 22.6 → 23.3 (+3%) / 21.9 → 22.4 (+3%) | 840 → 815 (−3%) / 727 → 740 (+2%) | MTP 2: 48.3 → 50.3, 47.5 → 49.3, 44.8 → 46.5 (+4%) | −9% (595 tok, no MTP) to +11% (20K) | 34,760 → 34,508 (−252, MTP, 40K ctx) |
| `coder-next` | not run | not run | 78.8 → 83.3, 78.6 → 82.8, 74.4 → 77.8 (+5%) | 435 → 1,679, 723 → 2,538, 736 → 3,394 (3.5-4.6x) | 52,036 → 51,784 (−252) |
| `small` | 19.8 → 19.4 / 18.2 → 18.5 (noise) | 161 → 159 / 122 → 122 (noise) | not run (no MTP) | — | not measured |

MTP acceptance is unchanged except `chat` (71-74% → 74-79%). The prefill jump on the GDN hybrids lines up
with CUDA GDN work in the range ([#31669](https://github.com/ggml-org/llama.cpp/pull/31669) replay instead
of rollback, [#33868](https://github.com/ggml-org/llama.cpp/pull/33868) fused conv-state/prologue); not bisected.

### Quality gate (KLD / PPL, B against A's logits)

| slot | A PPL | ln(PPL B / PPL A) | mean KLD | same top-1 |
|---|---:|---:|---:|---:|
| `coding` | 5.0663 | +0.0011 ± 0.0009 | 1.9e-4 | 99.84% |
| `chat` | 4.8086 | −0.0009 ± 0.0010 | 2.7e-3 | 98.07% |
| `big` | 5.0808 | −0.0004 ± 0.0004 | 1.0e-5 | 99.99% |
| `small` | 634.31 | (+0.316, artifact) | 9.0e-4 | 99.44% |

`chat` sits at the MoE noise floor measured in October (A vs itself: 2.39e-3). `small`'s ln(PPL) is an
artifact: the base PPL recomputed from the stored logits is 463 while A measured itself at 634, and B's own
PPL is 635. (Gemma-4's PPL on raw wikitext is high because it is an instruction-tuned QAT model.)

### Live checks after the swap

| check | result | October (b11819) |
|---|---|---|
| daily trio ready after `set daily` | 23 s; VRAM idx0 8,955 / idx1 31,086 / idx2 31,424 MiB | 37 s; 8,598 / 30,774 / 31,524 |
| LiteLLM `:4000`, plain + streaming | 6/6 correct | 6/6 |
| tool-call suite (×2) | `coding` 30/30, `chat` 30/30, `small` 28/30, `big` 30/30, `coder-next` 29/30 | 30, 29, 27, 29, 29 |
| 30-min soak, mean decode code / summary / Q&A | `coding` 56.5 / 51.8 / 48.5; `chat` 150.5 / 132.9 / 142.7; `small` 19.1 / 17.6 / 19.2 | 49.2 / 44.3 / 42.2; 133.2 / 117.9 / 126.3; 19.0 / 17.4 / 19.1 |
| soak needles | `chat` 32K: found, prefill 2,580 t/s; `coding` 117K: found, prefill 565 t/s | 33K: 932 t/s; 108K: 433 t/s |
| soak errors / VRAM drift | 0 / none | 0 / none |
| `big` (cold load, code decode, 62K needle) | 41 s, 45.7 t/s, found (prefill 748 t/s) | 13 s (cached), 41.8 t/s, found (637 t/s) |
| `coder-next` (cold load, code decode, 61K needle) | 171 s, 84.5 t/s, found (prefill 2,187 t/s) | 315 s, 80.0 t/s, found (340 t/s) |

Soak misses are unchanged in kind: `small`'s `repo_grep` picks `run_shell`; `coder-next` calls a tool on
`no_tool_2`; `chat` spends the soak's 1,200 / 3,000-token caps thinking (`finish=length`, empty content).

### What changed in behaviour

- Flags: `--defrag-thold` removed (unused). New, all default **off**: server tools, MCP proxy
  (`--ui-mcp-proxy*`), `--allow-unauthenticated-tools`, `--media-allow-private-urls`; plus `--ple` /
  `--shard` (Qwen4 engram), router-only `--models-memory-margin` / `--service-sock`. Full list:
  `flags-diff-b13237.txt`.
- `image_url`s pointing at localhost or private addresses are now refused unless
  `--media-allow-private-urls` is set. Base64 data URLs are unaffected. We set it in the `common`
  macro (owner's choice, ADR-0043 addendum), so localhost/LAN image URLs keep working.
- `llama-server --version` prints `version: 1.1.1-dev (build 13237, commit e985837fb)`.

## `chat-uncensored`: Qwen4-35B-A3B Heretic v3 vs stock `chat` (2026-12-14)

Heretic v3 UD-Q4_K_XL ([ADR-0047](adr/0047-chat-uncensored-qwen4-heretic-v3.md)) on idx1, b13237, with `chat`'s flags
(192k ctx, q8_0 KV, MTP n-max 2, effort low). It differs from stock in 44 dense tensors; experts, engram and MTP head are unchanged.

| | `chat-uncensored` | `chat` |
|---|---|---|
| Decode, 3 story prompts | 106.6 / 87.2 / 113.9 t/s (MTP accept 63–71 %) | 113–120 t/s (ADR-0042) |
| Prefill, 158.8k-token prompt | 1139 t/s; needle correct | – |
| VRAM | 30.8 GB idle, 30.9 GB after the long prompt | ~30.8 GB |
| Tool-call suite, 3 repeats | 43/45 | 44/45 |
| `write_escapes` alone, 20 repeats | 14/20 | 10/20 |
| Vision (shapes, colours, text) | correct | – |

- Both models fail `forced_choice` the same way: Qwen4 loops to `max_tokens` under a forced `tool_choice`.
- `write_escapes` failures are always `run_shell` (`printf > file`) chosen instead of `write_file`. Stock does it
  more, so the edit did not cause it.
- Raw data and the tensor-diff tools: `docs/data/chat-uncensored-qwen4-20261214/`.

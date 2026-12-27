# ADR-0059: `small-uncensored` becomes Qwen4-35B-A3B Heretic v3

- **Status:** Accepted
- **Date:** 2026-12-26
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- `small-uncensored` was dense Gemma-4-12B QAT Uncensored at 32k on the Titan X (idx0).
- Open WebUI sends about 16k tokens for a first "hi" (68 tool definitions plus the system prompt). Gemma needed
  119 s to read that.
- Copilot CLI's default prompt and tools did not fit its 32k context.
- Gemma used about 9.8 GB, so the trailer pipeline's voice step ([ADR-0058](0058-h3-multishot-trailer-pipeline.md)),
  which also runs on the Titan X, ran out of memory.
- `small` already runs Qwen4-35B-A3B on this card with its experts in host RAM
  ([ADR-0046](0046-small-qwen4-experts-in-ram.md)), and the Heretic v3 weights are on disk for `chat-uncensored`
  ([ADR-0047](0047-chat-uncensored-qwen4-heretic-v3.md)).

## Decision
- `small-uncensored` serves the Heretic v3 UD-Q4_K_XL file with exactly the flags of `small`: `--cpu-moe`, 128k ctx,
  q8_0 KV, vision, thinking off, no MTP (added on 2026-12-27, see the addendum). It keeps its 1 h ttl.
- It still shares idx0 with `small`; only one of them is loaded at a time.

## Results (b13237, idx0, 2026-12-26)
| | Gemma-4-12B (old) | Heretic v3 (new) | `small`, same day |
|---|---|---|---|
| Prefill, 16–18k-token prompt | 126–136 t/s | 153–157 t/s | 153–156 t/s |
| Decode | 14–15 t/s | 18 t/s | 18 t/s |
| VRAM | 9.8 GB at 32k | 6.9 GB at 128k | – |
| Tool-call suite, 3 repeats | not run | 45/45, 3.9 s/call | 45/45 (ADR-0046) |

- The Gemma speeds come from Open WebUI chats, the others from a fixed test prompt.
- A follow-up message reused 19,053 tokens from the cache and read 16 new ones.
- **Agent test:** Copilot CLI with its full prompt ran the H3 trailer workflow unattended on it in 49 min (two shots,
  one re-roll, upscale) while both V100s rendered. Its context peaked at about 51k tokens.

### PCIe x4 link on the Titan X (fixed 2026-12-27)
- The results above were measured with the Titan X link at **x4**. The kernel log shows x8 on the boots of 2026-12-12 and
  2026-12-14, and x4 on all three boots since 2026-12-24. The V100s stayed at x8.
- The owner reseated the card on 2026-12-27. The link is back at **x8** and holds gen 3 x8 under load.
- Re-measured at x8 with three runs per slot on an 18k-token prompt (not the same text as above):

| | x4 | x8 |
|---|---|---|
| Prefill, `small-uncensored` | 153–157 t/s | 201 t/s |
| Prefill, `small` | 153–156 t/s | 201–202 t/s |
| Decode after that prompt, both slots | 18 t/s | 18 t/s |

- **The link mattered for prefill (about 30% faster at x8), not for decode.**
- **Decode is not slower than in ADR-0046.** It falls as the context fills: `small` writes 22.3 t/s after a short prompt
  (ADR-0046: 22.5–23.3) and 19.1 t/s after 14k tokens.
- **Prefill matches ADR-0046 too, on the same text.** ADR-0046's repetitive filler prompt (14.5k tokens) reads at 228 t/s,
  against 233–235 t/s then. Ordinary text of that length reads slower (207–208 t/s).
- **A 250 W cap on the Titan X changes nothing** (201–204 t/s prefill, 18 t/s decode on the 18k prompt). At the 250 W cap the
  card averages only about 175 W in prefill and 153 W in decode, so the usual 200 W cap is not the limit. ADR-0046 was also
  measured at 200 W.

## Consequences
- Faster prefill and a modest decode gain; four times the context, much less VRAM, and it handles Copilot CLI's full prompt.
- No thinking phase any more, and a different writing style from Gemma.
- Copilot BYOK budget is now 118784 + 8192 tokens; the `small-uncensored-none` entry is gone.
- **Rollback:** the Gemma files stay in `models/gemma-4-12b-uncensored/`. Restore the block from
  `git show 7b0beef:config/llama-swap.base.yaml` and the budget in `scripts/copilot-byok.sh`, then run
  `llama-swap-mode.py set daily`.

## Addendum 2026-12-27: MTP on the Titan X
- [ADR-0017](0017-p100-hbm-ecc-death-titan-x-stopgap.md) removed MTP from idx0 in July because it crashed on the Maxwell
  card. That was Gemma-4 with a separate draft model on an older llama.cpp. Qwen4 has its MTP head in the main file.
- **It works with Qwen4 on b13237.** No crash in about 90 minutes of testing: 18k and 103-111k-token contexts, stories of
  3,000-4,000 tokens, 12/12 tool calls, images and 8 replies cancelled midway. Similar crashes are reported upstream
  (llama.cpp #33673), so this is not proof that it never happens.
- **`small-uncensored` now uses it:** draft 2, minimum confidence 0.6, draft batch 128, q8_0 draft KV.

| t/s | No MTP | MTP, chosen flags |
|---|---|---|
| Decode, code | 23.3 | 31.4 |
| Decode, JSON list | 23.3 | 33.7 |
| Decode, short story | 23.2 | 22.0 |
| Decode, summary of an 18.5k-token prompt | 17.6 | 25.3 |
| Prefill, that prompt | 195 | 167 |

- **At 103k tokens of context** decode was 14.7-15.2 t/s against 7.9-8.4, and prefill 119.5 against 128. This used the
  default draft batch and draft KV. It was not repeated with the chosen flags.
- **Tradeoff:** a first read is about 15% slower. At 18.5k tokens MTP wins once the reply has about 1 token per 20 new prompt
  tokens. Cached text is not read again, so agent sessions gain. A large new file with a short answer loses a little.
- **Why the small draft settings:** the trailer's voice step (ChatterBox, [ADR-0058](0058-h3-multishot-trailer-pipeline.md))
  shares the card.

| Setup | Voice step | VRAM free at the peak | Prefill, 18.5k tokens |
|---|---|---|---|
| No MTP | OK | 1171 MiB | 195 t/s |
| MTP, default draft batch and KV | **out of memory** | - | 187 t/s |
| MTP, draft batch 512 | OK | 372 MiB | 181 t/s |
| **MTP, draft batch 128, q8_0 draft KV (chosen)** | OK | 310 MiB, with a longer (9.9 s) line | 167 t/s |
| MTP, draft batch 512, main batch 1024 | OK | 830 MiB, with the longer line | 133 t/s |

- The longer line costs about 160 MiB, so draft batch 512 would have about 210 MiB left with it.
- **If the voice step runs out of memory:** use the last row (`--spec-draft-n-ubatch 512 --ubatch-size 1024`).
- `small` stays without MTP for now. The P=2 pools of the heavy-coding and agentic modes were not tested with it.
- **Data:** `docs/data/mtp-titan-x-20261227/`.

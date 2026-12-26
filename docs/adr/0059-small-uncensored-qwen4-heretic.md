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
  q8_0 KV, vision, thinking off, no MTP. It keeps its 1 h ttl.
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

### The Titan X link is at PCIe x4
- Both Qwen4 slots are slower than ADR-0046 measured (230–250 t/s prefill, 22.5–23.3 t/s decode).
- The kernel log shows the Titan X link at **x8** on the boots of 2026-12-12 and 2026-12-14, and at **x4** on all three boots since
  2026-12-24. The V100s are still at x8.
- With the experts in RAM, the link is a likely cause of the slowdown. This is not proven: nothing was measured at x8 again.

## Consequences
- Modest speed gain today; four times the context, much less VRAM, and it handles Copilot CLI's full prompt.
- No thinking phase any more, and a different writing style from Gemma.
- Copilot BYOK budget is now 118784 + 8192 tokens; the `small-uncensored-none` entry is gone.
- **Rollback:** the Gemma files stay in `models/gemma-4-12b-uncensored/`. Restore the block from
  `git show 7b0beef:config/llama-swap.base.yaml` and the budget in `scripts/copilot-byok.sh`, then run
  `llama-swap-mode.py set daily`.

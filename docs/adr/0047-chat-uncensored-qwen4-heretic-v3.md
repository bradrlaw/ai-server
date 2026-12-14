# ADR-0047: `chat-uncensored` becomes Qwen4-35B-A3B Heretic v3

- **Status:** Accepted
- **Date:** 2026-12-14
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- The uncensored chat slot was `chat-uncensored-q6`: Qwen3.6-35B-A3B "uncensored-heretic Native-MTP-Preserved"
  Q6_K on idx1. `chat` moved to Qwen4-35B-A3B on 2026-12-13 ([ADR-0042](0042-qwen4-35b-a3b-evaluation.md)),
  so the uncensored slot was a generation behind.
- The owner asked for a Qwen4 abliterated model. He had heard that some are poor or risky.
- **Quant policy:** Q4_K_XL/Q4_K_M or Q8 only.

### Candidates (Hugging Face, 2026-12-14)
| Repo | Method / evidence | Verdict |
|---|---|---|
| **OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v3-GGUF** | Heretic, 44 dense tensors edited (layers 18–39 `ffn_down_shexp`, 16 `ssm_out`, 6 `attn_output`); experts, engram and MTP head untouched. Card: refuses 2/208 harmful prompts (stock 206/208), MMLU 81.51 vs 81.58 %, HumanEval 92.5 %. Built on Unsloth's UD-Q4_K_XL | **Chosen** |
| SC117 abliterated-UD | Edits routed experts too; card still shows about 10 % refusals with thinking off; repo discussions report refusals coming back (#21) and a regression after the MTP update (#18) | Runner-up |
| huihui-ai abliterated | Author calls it a crude proof-of-concept | Avoid |
| AtomicChat | Q8 lost 4–5 points on a commonsense benchmark; files keep changing | Avoid |
| Kujirachan CHiPS | Preview, unpublished method, +4.4 % perplexity | Avoid |
| synthetic0x V2 | More repetition loops reported | Avoid |
| RP/NSFW fine-tunes, gated repos | Not general-purpose, or can't be checked | Avoid |

**The main risk is the file itself, not the method.** Late November 2026 saw GGUF uploads whose chat templates
had been swapped for malicious ones. The checks below cover that.

## Decision
- Serve OS-Software Heretic v3 **UD-Q4_K_XL**, pinned to revision `a31d2884817f3a887bf3df014d9ac4106a287b18`, as
  **`chat-uncensored`** (renamed from `chat-uncensored-q6`).
- It mirrors `chat`'s flags: stock Q8_0 engram (`--ple`), stock mmproj-F16, 192k ctx, q8_0 KV, `draft-mtp` n-max 2,
  `--reasoning-effort low`, all on the GPU (idx1, so it swaps with `coding`/`big`/`flash`; matrix set `qw`).
- **Shard 2 is a symlink** to the stock `chat` shard 2: same sha256 (`419b9385…`). Only shard 1 (24.7 GB) is new.
- The Qwen3.6 heretic Q6_K moved to `models/cold/qwen3.6-35b-a3b/` (HDD); it is not deleted.

## Integrity checks
- Shard 1 sha256 `527d0266…` matches the Hugging Face `x-linked-etag`.
- GGUF metadata and the chat template (sha `50383841…`) are byte-identical to stock Unsloth Qwen4-35B-A3B;
  tensor names, types and shapes match too.
- A tensor diff against stock (`docs/data/chat-uncensored-qwen4-20261214/gguf_tensor_diff.py`, 911 tensors)
  finds **exactly the 44 tensors the repo's NOTICE lists**, and nothing else.
- While checking this we found that the server's RAM flipped bits with XMP on; see the
  [ADR-0035](0035-kernel-crash-hardening.md) addendum of 2026-12-14. The final diff was run with XMP off.

## Results (b13237, idx1, 2026-12-14)
| | `chat-uncensored` (Heretic v3) | `chat` (stock, reference) |
|---|---|---|
| VRAM | 30.8 GB idle; 30.9 GB after a 159k-token prompt | same build, same flags |
| Decode (MTP n2) | 87–114 t/s, acceptance 63–71 % | 113–120 t/s (ADR-0042) |
| Prefill | 1139 t/s at 159k tokens | – |
| Needle at ~159k ctx | correct | – |
| Tool-call suite, 3 repeats | 43/45 | 44/45 |
| `write_escapes`, 20 repeats | 14/20 | 10/20 |
| Vision (shapes + text) | correct, 2.6 s | – |
| Mild refusal smoke (5 prompts, thinking off) | 5/5 answered | 4/5 (refused a shoplifting-techniques prompt) |

- Both models fail `forced_choice` the same way. That is the known Qwen4 loop under a forced `tool_choice`.
- `write_escapes` misses are both models choosing `run_shell` (`printf > file`) over `write_file`.
  Stock Qwen4 does it more often, so it is not a Heretic regression.
- Two of three 2000-token story prompts ran to `max_tokens`. The cause was not investigated.
- **Data:** `docs/data/chat-uncensored-qwen4-20261214/`. Refusal outputs were not kept.

## Consequences
- The uncensored slot gets the same model generation, context, vision and MTP as `chat`.
- It still shares idx1 with `coding`. Loading it unloads `coding` until the next `set daily` or a `coding` request.
- Clients renamed: LiteLLM `model_list`, Copilot BYOK (`scripts/copilot-byok.sh`), aichat example config,
  pi README, ComfyUI `FREE_GPU_KEEP` (the installed `comfyui-secure` unit needs reinstalling).
  Open WebUI shows the model under its new id.
- **Rollback:** restore the `chat-uncensored-q6` block from `git show 65062b8:config/llama-swap.base.yaml`, point it at
  `models/cold/qwen3.6-35b-a3b/…-Q6_K.gguf` (or move the file back to NVMe for load speed), restore the LiteLLM and
  client names, then run `llama-swap-mode.py set daily`.
- An optional 200 MB LoRA form of the same edit exists in the repo's `lora/` directory. It is not used.

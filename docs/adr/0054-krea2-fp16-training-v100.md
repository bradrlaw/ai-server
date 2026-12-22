# ADR-0054: Patch ai-toolkit so Krea 2 LoRA training works in fp16 (~4× faster) on the V100s

- **Status:** Accepted
- **Date:** 2026-12-20
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- Krea 2 LoRA jobs in ai-toolkit (ADR-0020, ADR-0052) used `train.dtype: bf16` and ran at
  ~15–18 s/step on a V100. A 3000-step run took ~15 hours.
- V100 (sm_70) has no bf16 tensor cores. Measured on idx1 (torch 2.6, cu124): a large bf16 GEMM
  runs at ~9 TFLOPS against ~78 TFLOPS in fp16, so a bf16 job is GEMM-bound.
- Attention was slow too, and not because of the degenerate attention mask in upstream issue
  ostris/ai-toolkit#1120 (that issue was measured on ROCm). Krea 2 uses grouped-query attention
  (48 query, 12 KV heads, `enable_gqa=True`). PyTorch's SDPA does GQA only on the flash, cuDNN and
  math kernels, and flash/cuDNN need sm_80+. The memory-efficient kernel only supports fp16, not
  bf16, on sm_70. So every Krea 2 attention call on a V100 ran on the math kernel. Dropping the
  mask saved ~6% of attention time (<1% per step).
- Stock fp16 (`train.dtype: fp16`) ran at ~4.5 s/step but ~15% of steps were NaN ("loss is nan",
  6 of 40). A forward hook traced it to the residual stream of the single-stream blocks: a block's
  input reached |x| ≈ 53,696, and fp16's max is 65,504.
- ComfyUI already runs Krea 2 *inference* in fp16 on these cards.
- A first full fp16 run with only fixes 1-2 below (no NaN steps, normal-looking loss) was **broken**.
  ai-toolkit has no loss scaling: its GradScaler code is commented out in `SDTrainer.py`. The LoRA
  params are fp32 (`BaseSDTrainProcess` forces the trained network to fp32), but the activation
  gradients reaching them flow back through the fp16 model and mostly underflowed.
  - At step 500 the median LoRA `|B|` was 0.018. The bf16 run had 0.65 at step 750.
  - Block 0 absorbed the learning instead and blew up: its `mlp.up` `|B·A|` was 28, against 0.8 in bf16.
  - Its samples turned to the same noise for every prompt from step 750.

## Decision
- `scripts/patch-ai-toolkit-krea2-fp16.py` patches
  `extensions_built_in/diffusion_models/krea2/src/mmdit.py` (1, 2) and
  `extensions_built_in/sd_trainer/SDTrainer.py` (3):
  1. **fp32 residual stream.** When a `SingleStreamBlock` runs in fp16 (its modulation `vec`
     is fp16), the residual `x` and the gated adds are kept in fp32. The pre/post RMSNorm outputs
     are cast back to fp16, so every matmul still runs in fp16. `LastLayer` casts its normed input
     to the modulation dtype, which ends the fp32 stream.
  2. **Expanded K/V heads.** In fp16 on CUDA cards below sm_80, `attention()` repeats the K/V
     heads (`repeat_interleave`) and calls SDPA without `enable_gqa`, so it can use the
     memory-efficient kernel.
  3. **Dynamic loss scaling** for `train.dtype: fp16` (any model):
     - a `torch.amp.GradScaler` (init 2^16, growth every 500 steps) scales the loss for every
       `accelerator.backward`;
     - it unscales the fp32 LoRA grads before clipping;
     - `scaler.step` skips a step whose grads overflow, then the scaler updates.
     - Scale changes are logged as `[aiserver] loss scale ...`.
- bf16 and fp32 jobs, and fp16 on sm_80+ cards, keep the stock code paths. A unit test on idx1
  found the patched block and `LastLayer` bit-identical to stock in bf16 (forward and grad).
- `install-ai-toolkit.sh` step 5 re-applies the patch after every checkout. It anchors on exact
  upstream text and is idempotent (marker comment). If upstream moves an anchor, the script changes
  nothing and exits 2, and the installer only warns, because bf16 jobs don't need the patch.
- To use it, set `train.dtype: fp16` in the job (ai-toolkit UI: the Advanced config editor; the
  simple form's "Data Type" is the *save* dtype).

## Measurements (idx1, the first identity-LoRA job config: 512/768 buckets, rank 32, qfloat8, low_vram)
| variant | train_loop avg | NaN steps |
|---|---|---|
| bf16 (stock) | 14.8 s | 0 / 20 |
| fp16 (stock) | 4.48 s | 6 / 40 |
| fp16 + fp32 residual | 4.95 s | 0 / 30 |
| fp16 + fp32 residual + expanded K/V (this patch, in tree) | **3.9–4.0 s** | 0 / 40 |

Peak VRAM for the patched fp16 run was ~24.8 GB.

LoRA growth, median `|B|` over the 256 LoRA modules (largest `|B·A|` block in brackets):
| run | step 250 | step 500 | step 750 |
|---|---|---|---|
| bf16 (stock) | — | — | 0.65 (block 9) |
| fp16, fixes 1-2 only | 0.017 (block 0) | 0.018 (block 0, 9.5) | 0.036 (block 0, 28): noise samples |
| fp16, fixes 1-3 | **0.37** (block 21) | | |

Full 3000-step runs, same config (median `|B|` / median `|B·A|` / max `|B·A|`, top block):
| run | step 1500 | step 3000 (final) | wall time |
|---|---|---|---|
| bf16 (stock) | 0.92 / 0.68 / 7.1 (block 11) | 1.37 / 1.14 / 13.1 (block 11) | ~15 h |
| fp16, fixes 1-3 | 0.96 / 0.70 / 7.1 (block 11) | 1.33 / 1.15 / 13.7 (block 11) | **3 h 17 min** |

The fp16 run had 0 NaN steps. The loss scale grew from 2^16 to 2^20 and settled around 2^18-2^19
with a few overflow back-offs. It averaged ~3.3 s/step of training alone (~3.6-4.1 s while the
other V100 was also training), plus ~80 s per 4-image sample round. The LoRA grew the same way
as the bf16 one, in the same blocks.

## Consequences
- Positive: Krea 2 LoRA steps are ~3.8× faster. A 3000-step job takes ~3.5 h instead of ~15 h.
- Negative / trade-offs:
  - fp16 and bf16 LoRAs match in weight growth over a full run (table above). Image quality is
    judged from the samples at matching steps.
  - The fp32 residual stream costs a little VRAM: the checkpointed block inputs are fp32.
  - "No NaN steps" is not a sufficient test of fp16 training. Check that the LoRA weights grow at
    a rate comparable to bf16 (median `|B|` per checkpoint) before trusting a run.
- Follow-ups:
  - Re-check the anchors when bumping `AITK_REF`.

## Alternatives considered
- **Apply the #1120 mask patch only.** On a V100 it saves <1% per step, because bf16 + GQA forces the
  math kernel with or without the mask.
- **Clamp with `nan_to_num`, as ComfyUI does for Flux in fp16.** Clamping distorts the residual
  stream exactly where it is largest. Keeping it in fp32 is exact and costs ~10% of the fp16 step.
- **Upgrade torch or ai-toolkit.** The pinned torch 2.6 / CUDA 12.x stack is required for sm_70
  (ADR-0020). Even upstream's latest SDPA has no GQA on the memory-efficient kernel.
- **Split one job over both V100s / run two jobs.** idx1 serves the `coding` LLM, and the GPU lease
  (ADR-0052) is designed around one training card.

## Addendum 2026-12-21: fp16 on Krea 2 Raw at 1024
A full identity-LoRA run used this patch on **Krea 2 Raw** (bf16 weights, qfloat8) at a single
`[1024]` bucket: rank 32, lr 2e-4, EMA 0.99, 2000 steps, loss masks, on idx2 under a GPU lease.
- ~9.3 s/step, 2000 steps in **5 h 10 min**, ~25.7 GB peak VRAM, 0 NaN or mask errors.
- The owner rated the 1500 and 2000 checkpoints, rendered on Turbo, clearly better than the
  512/768 run measured above: good likeness on almost every render, almost no artifacts.
- Krea's technical report says Raw was pretrained at 256, 512 and 1024 px (never 768), so identity
  LoRAs on this server now train on Raw at 1024.

## Addendum 2026-12-22: skip steps with no gradients
The loss scaling now skips a step when no LoRA param has a gradient. ai-toolkit swaps a NaN loss for
a graph-less zero, and `GradScaler.step()` asserts on an optimizer with no inf checks, so before
this one NaN step crashed an fp16 job. It now logs `[aiserver] no gradients this step (nan loss?):
optimizer step skipped` and continues. Found while bringing up MiniMax-H3 in fp16 (ADR-0056).

# ADR-0056: Patch ai-toolkit so MiniMax-H3 LoRA training runs on the V100s (bf16 and fp16)

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- ai-toolkit trains MiniMax-H3 video LoRAs from Comfy-Org's pre-quantized int8 ConvRot checkpoints
  (`qtype: convrot8`). A short probe on idx2 (384 px, 39 frames with audio, LoRA rank 16, adamw8bit,
  low_vram, the H3 training adapter v3) showed that stock ai-toolkit can't train H3 on sm_70 in
  either dtype:
  - **bf16** crashes on step 0 with a Triton PTX error, "Feature '.bf16' requires .target sm_80 or
    higher". ConvRot's fused Triton kernels (int8 activation quant, int8 epilogue, GEMV) load and
    store bf16, which ptxas rejects below sm_80. `convrot_quant.py` already has torch fallbacks
    for these kernels (used when Triton is missing). Forcing those fallbacks makes bf16 train at
    ~19.2 s/step.
  - **fp16** gives "loss is nan" on step 0, with or without Triton. The trainer then swaps the NaN
    loss for a graph-less zero, so no LoRA param gets a gradient, and our loss-scaling GradScaler
    (ADR-0054) asserts "No inf checks were recorded for this optimizer".
- The fp16 overflow points are the ones the ComfyUI H3 fp16 node already fixes for inference
  (ADR-0041): condition_proj outputs reach ~96k, the residual stream ~4.3M, and attention out_proj /
  MLP fc2 outputs exceed fp16's 65,504.
- V100 bf16 GEMMs run at ~9 TFLOPS against ~78 in fp16 (ADR-0054), so fp16 is the fast path.

## Decision
`scripts/patch-ai-toolkit-h3-v100.py`, run by `install-ai-toolkit.sh` step 5 after the torch 2.6
and Krea 2 fp16 patches (optional: a moved anchor only warns, like the Krea 2 patch):
- **A. bf16 Triton fallback** (`toolkit/util/convrot_quant.py`): `_triton_dtype_ok()` sends bf16
  tensors on pre-sm_80 CUDA cards to the existing torch fallbacks at the four Triton call sites.
  fp16/fp32, and every dtype on sm_80+, keep Triton.
- **B. fp16 overflow fixes** (`minimax_h3/src/transformer.py`), active only when the block weights
  are fp16:
  - condition_proj runs in fp32 (it is unquantized and never a LoRA target).
  - The residual stream, the AdaLN modulation and the gated adds stay in fp32 in the token refiner
    and the DiT blocks. Attention and MLP inputs are cast back to fp16, so the matmuls stay fp16.
  - Attention out_proj and MLP fc2 run as `f(x / K) * K` with K = 64 and 256. These are bias-free
    linears, and their int8 activation quant is per row, so the rescale is exact. The SwiGLU
    product is formed in fp32 first.
- **C. No-gradient guard** (in `scripts/patch-ai-toolkit-krea2-fp16.py`, ADR-0054's loss scaling):
  when the grad scaler is on and no optimizer param has a gradient (a NaN loss was zeroed), skip
  unscale/step/update, print `[aiserver] no gradients this step (nan loss?): optimizer step
  skipped`, and continue. Without it any NaN step crashes an fp16 job.

fp16 training needs both B and the loss scaling from the Krea 2 patch.

## Measurements (idx2 under a GPU lease, probe config above)
| Config | s/step | Result |
|---|---|---|
| stock bf16 | — | Triton PTX error on step 0 |
| stock fp16 | — | NaN loss on step 0, GradScaler assert |
| bf16 + A (Triton on, falls back) | 19.2 | trains; same speed as Triton forced off |
| **fp16 + A + B + loss scaling** | **7.6** | trains, **~2.5× faster than bf16** |

- fp16, 20 steps: finite loss (0.11-1.9, same range as bf16), gradients on all 416 LoRA params
  every step, no loss-scale backoffs, LoRA median `|B|` 0.17 across all 208 modules at step 20.
- Sampling (12 steps) works in both dtypes. Step-0 samples (LoRA still zero) agree between fp16 and
  bf16: Y PSNR 29.1 dB, SSIM 0.96, mean luma 121.6 vs 120.6 (no black or NaN frames).
- Guard C: a NaN loss forced on step 3 was skipped with the log line above; training continued.

## Consequences
- Positive: H3 LoRAs train on the V100s, and fp16 is ~2.5× faster than bf16.
- Negative / trade-offs: three more upstream files carry local patches. Upstream changes to the
  H3 transformer or ConvRot will need the anchors re-checked (the installer warns, and H3 jobs
  must then use bf16 or wait for a fix).
- Follow-ups / things to watch:
  - Only short probes so far. Watch the first full fp16 H3 LoRA run: loss-scale backoffs, samples
    vs a bf16 run, and whether the fp32 residual raises peak VRAM at higher resolutions/frames.
  - The x/K rescale multiplies the out_proj/fc2 backward gradients by K in fp16. The GradScaler
    absorbs this (it backs off if they overflow).

## Alternatives considered
- **Train H3 in bf16 only (A without B).** Works, but at ~19 s/step against ~7.6.
- **Clamp with `nan_to_num`.** Distorts the residual where it is largest; fp32 is exact and cheap.
- **Unquantized H3 weights.** Only the int8 ConvRot checkpoints are local; not tried.

## Addendum 2026-12-27: auto-captioning

- **Problem:** the UI's auto-caption job (Qwen3-VL, bf16, qtype `convrot8`, both defaults) failed on every
  image with `NameError: 'tl' is not defined`, yet ended as "completed". The captioner logs per-file errors
  and carries on, so check that caption files exist, not the job status.
- **Cause:** text generation uses ConvRot's Triton decode kernels, which training never reaches. With Triton
  3.2 (paired with torch 2.6) on sm_70 they don't compile in any dtype.
- **Fix (part C of `scripts/patch-ai-toolkit-h3-v100.py`):** `_triton_decode_ok()` makes cards below sm_89
  skip those kernels and use the existing `torch._int_mm` path. The training path is unchanged.
- The script now checks each edit instead of one marker per file, so rerunning it upgrades an older patched
  install.
- **Checked on a V100:** `convrot8` layers match the Triton-free path in fp32/fp16/bf16 (relative
  difference at most 5e-4), and the real captioner wrote 5 of 5 captions at ~3.3 s per image. `convrotw4a8` also works
  but took ~22 s per image, so keep `convrot8`.

# ADR-0049: Exact-math fp16 fix node for Qwen-Image on the V100s

- **Status:** Accepted
- **Date:** 2026-12-14
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- The status page's per-instance **fp16** toggle starts ComfyUI with `--fp16-unet`. That flag
  applies to every model on the instance. Until now only MiniMax-H3 was validated, with its own
  overflow-fix node (see the H3 section in `docs/benchmarking.md`).
- The owner found that **Qwen-Image-Edit renders black** on `comfyui-open` with fp16 on, and correctly
  with it off. QwenImage only supports bf16/fp32. The V100 has no bf16, so the default is the fp32
  fallback, which is about 4× slower than fp16 tensor cores.
- Measured in fp32, several values exceed fp16's 65504:
  - the residual streams, up to 3.6e9 (image) and 2.4e10 (text);
  - five linear outputs, up to 2.6e7 (`img_mlp` fc2).
  ComfyUI 0.48.2 has no handling for this.
- The owner chose to keep the global toggle and fix Qwen-Image, rather than restrict fp16 per model.

## Decision
- **New tracked node** `scripts/comfyui-qwen-image-fp16-node.py`. `install-comfyui-instances.sh`
  deploys it to `comfyui/custom_nodes/qwen_image_fp16_fix.py`, next to the H3 node. ComfyUI core
  stays unmodified.
- The node patches `comfy.ldm.qwen_image.model`: the transformer block, attention, the last layer
  and `_forward`. It activates only when the model is built in fp16, so bf16/fp32 runs are untouched.
- **The math stays exact** (no clamping):
  - fp32 residual streams; norm/modulate/gate math in fp32;
  - overflowing linears computed as `W(x/K) + b/K` in fp16 with power-of-two K (32–4096), rescaled in fp32;
  - fp32 q/k RMSNorm; v stays scaled through attention.
- **Overflow safety net:** an inf flag accumulates on the GPU, with one sync per step. A step that
  overflowed reruns with K ×256, then ×65536.
- **Memory-lean by design.** Dynamic VRAM leaves only about 1.1–1.3 GB for activations on a warm
  32 GB card, so:
  - each weight is cast once per call, through ComfyUI's `CastBiasWeightContext`, or ComfyUI-GGUF's
    own `cast_bias_weight` for GGUF layers;
  - the FFN hidden layer stays in fp16, and only the fp32 GELU input is chunked.

## Consequences
- **Results** (Qwen-Image-Edit-2509 fp8 + Lightning 4-step, 1024², one V100):
  - **18.7 s warm** (25.9 s first run) vs **78–80 s** in fp32, about 3–4× faster;
  - PSNR 28.5 dB vs fp32 (bf16 drift is 30.9 dB);
  - five back-to-back renders with no OOM;
  - GGUF Q8_0 also works (20.9 s warm).
  Details: `docs/benchmarking.md` → "Qwen-Image-Edit — native fp16 on V100".
- The first version (fp32 weight copies, a sync per linear) was correct but OOMed on every second
  warm render. Future fp16 fixes on this stack must count activation memory against roughly 1 GB.
- `attn1_patch` hooks see v divided by `K_QKV` (32). No installed node uses them on Qwen-Image.
- The fix is tied to ComfyUI's QwenImage internals (forward signatures, `timestep_zero_index`,
  the cast helpers). Re-validate after every ComfyUI upgrade (ADR-0041 process): render fp16 and
  fp32 and compare.
- Not validated: plain Qwen-Image text-to-image (same class, should work) and Edit-2511. Qwen-Image
  2.1 is a separate module and is not patched.
- `--fp16-unet` stays global and off by default. Other models on the instance can still come out
  black in fp16.
- Deploy is an owner step: `sudo scripts/install-comfyui-instances.sh`. It restarts both instances,
  and the fp16 toggle state in `/run/comfyui-fp16/` survives the restart.

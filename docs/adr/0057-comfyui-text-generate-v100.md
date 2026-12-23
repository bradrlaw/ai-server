# ADR-0057: ComfyUI text generation (Generate Text / prompt upsamplers) on the V100s

- **Status:** Accepted
- **Date:** 2026-12-23
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
The ComfyUI P-Image text-to-image template feeds its prompt through a prompt upsampler: a
`TextGenerateV2` ("Generate Text") node on `p-image-oss_prompt_upsampler_w4a8.safetensors` (an
~10B Qwen3.5-style model with MTP heads, loaded as CLIP type `minimax`). On the V100s it failed
three different ways, one after the other:

1. **dtype crash.** On a GPU without bf16, generation runs in fp32 (`llama.generate_dtype`). The
   fused quantized linear (`comfy/ops.py` `_try_quantized_linear_input_act` → comfy_kitchen
   `linear_input_act`) returns `params.orig_dtype` (bf16), while the KV cache is fp32, so SDPA
   raised `query.dtype bf16, key/value float`. The weight-only path already casts the weight to
   the input dtype; the fused path did not. Only reproduces under the real server (dynamic VRAM).
2. **OOM in decode.** With the dtype fixed, prefill passed but the first decode steps OOMed
   (23.4 GB "in private pools"). The decoder runs under ComfyUI's malloc graph / CUDA-graph
   capture, and on V100 every captured layer keeps its per-token temporaries: the eager w4a8
   path decodes 4-bit weights through fp32, and a plain fp16 model still casts each weight to
   fp32 (lm_head alone 3.79 GiB). Graphs are only used by autoregressive decoders (text
   encoders' generate, music AR, sheetsage, raft, sensenova), not by diffusion models.
3. **Very slow.** comfy_kitchen's CUDA backend is off (needs CUDA 13 and sm_75+), so the eager
   fallback unpacks every 4-bit weight per token: 6.4 ms for one 4096×12288 layer at one token,
   1.6 tok/s overall. A thinking-mode rewrite (template max 1536 tokens) would take minutes.

## Decision
- **Patch `comfy/ops.py`** (`scripts/patches/comfyui-quant-linear-out-dtype.patch`): in
  `_try_quantized_linear_input_act`, `weight = weight.to(dtype=x.dtype)` before the fused call.
  For a `QuantizedTensor` this only changes `orig_dtype` (no data copy), and on bf16 GPUs it is a
  no-op. ComfyUI's own AGENTS.md keeps dtype policy in the ops layer, not in model code.
- **Run both instances with `--disable-cuda-graphs`** (`scripts/comfyui-{open,secure}.service`).
- **Decode the upsampler to plain fp16 once** with `scripts/comfyui-dequant-fp16.py` →
  `comfyui/models/text_encoders/p-image-oss_prompt_upsampler_fp16.safetensors` (19.3 GB, local).
  Choose it in the upsampler's CLIPLoader instead of the w4a8 file. The w4a8 file still works
  with the patch and flag, just ~4× slower.

## Measurements (idx2, throwaway server :8198, same prompt and settings)
| upsampler file | CUDA graphs | result |
|---|---|---|
| w4a8, unpatched | on | dtype crash in prefill |
| w4a8, patched | on | OOM on decode step 3 |
| w4a8, patched | off | OK, 1.64 tok/s (128 tokens 77 s) |
| fp16 | on | OOM (3.79 GiB lm_head fp32 cast) |
| fp16 | off | OK, 6.9-7.1 tok/s; thinking on 304 tokens 44 s |

fp16 vs w4a8 text for the same seed differed by one phrase. Converter checks: int8 ConvRot layers
match the int8 grid to 2e-4 (fp16 rounding); w4a8 layers differ 0.9% from the quantized kernel,
which also rounds activations to int8 (fp16 keeps them full precision). VRAM ~18.4 GB loaded.

## Consequences
- Positive: the P-Image template's Generate Text step works on both instances; ~4.3× faster
  with the fp16 file.
- Negative: 19.3 GB more on the NVMe. Other autoregressive decoders lose CUDA-graph replay (they
  hit the same fp32-cast problem on V100 anyway). The ops.py patch must be re-applied after a
  ComfyUI update (`git -C /srv/ai/comfyui apply ...`), like ADR-0053.
- Watch: upstream fixing the fused-path dtype (drop the patch); a future quant release of the
  upsampler (re-run the converter); still slower than llama.cpp would be for a 10B model.

## Alternatives considered
- **Cast q/k/v in `qwen35.py`** — model-code dtype cast, against ComfyUI's ops-layer rule and
  per-model.
- **Pre-decode to int8 (keep `int8_tensorwise`)** — bit-identical but only 4× faster per layer
  (eager int8 still converts the weight each call); fp16 is ~40× faster per layer.
- **Generate in fp16 on V100** — Qwen-style residuals overflow fp16; not attempted.
- **Route the upsampler through llama-swap** — needs a custom node and a GGUF of this fine-tune.

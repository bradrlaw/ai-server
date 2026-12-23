# ADR-0057: ComfyUI fused quantized linear returns the activation dtype (V100)

- **Status:** Accepted
- **Date:** 2026-12-23
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
A ComfyUI template ran its prompt through a w4a8-quantized ~10B LLM in a `TextGenerateV2`
("Generate Text") node. On the V100s it crashed in prefill with `query.dtype bf16, key/value
float`. On a GPU without bf16, generation runs in fp32 (`llama.generate_dtype`). The fused
quantized linear (`comfy/ops.py` `_try_quantized_linear_input_act` → comfy_kitchen
`linear_input_act`) returns `params.orig_dtype` (bf16) instead of the input dtype. The
weight-only path already casts the weight to the input dtype; the fused path did not. It only
reproduces under the real server (dynamic VRAM), not in a bare-script load.

With the dtype fixed, that model still OOMed in decode under ComfyUI's CUDA-graph capture and ran
at 1.6 tok/s with graphs off (comfy_kitchen's CUDA backend needs CUDA 13 and sm_75+, so the eager
fallback unpacks every 4-bit weight per token). The owner dropped that workflow, so neither
`--disable-cuda-graphs` nor an fp16 conversion was adopted. Other Generate Text workflows (e.g.
H3-Image prompt enhance) already work with graphs on.

## Decision
Patch `comfy/ops.py` (`scripts/patches/comfyui-quant-linear-out-dtype.patch`): in
`_try_quantized_linear_input_act`, `weight = weight.to(dtype=x.dtype)` before the fused call. For
a `QuantizedTensor` this only changes `orig_dtype` (no data copy), and it is a no-op whenever the
dtypes already match (all bf16 GPUs, and fp16/fp32 paths that never mismatched). ComfyUI's own
AGENTS.md keeps dtype policy in the ops layer, not in model code.

## Consequences
- Positive: activation-quantized (w4a8-style) layers no longer crash fp32 generation on the V100s.
- Negative: must be re-applied after a ComfyUI update (`git -C /srv/ai/comfyui apply ...`), like
  ADR-0053.
- Watch: upstream fixing the fused-path dtype (drop the patch). If a future text-generation
  workflow OOMs in decode on V100, `--disable-cuda-graphs` is the measured fix (graphs are only
  used by autoregressive decoders, not diffusion models).

## Alternatives considered
- **Cast q/k/v in `qwen35.py`**: a per-model dtype cast in model code, against ComfyUI's ops-layer rule.
- **`--disable-cuda-graphs` + fp16-decoded upsampler** (measured 1.6 → 7 tok/s): only needed for
  the dropped workflow; the flag would also apply to every other Generate Text node.

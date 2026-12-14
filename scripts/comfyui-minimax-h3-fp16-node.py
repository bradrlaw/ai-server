# MiniMax H3: exact-math fp16 fixes for GPUs without bf16 support (Volta/V100 etc.)
#
# H3's supported_inference_dtypes is [bf16, fp32], so pre-Ampere cards fall back to
# fp32 manual-cast (~11x slower than native fp16 on a V100). Forcing --fp16-unet
# alone produces black frames because three places in the model genuinely exceed
# fp16's max representable value (65504):
#
#   1) condition_proj: Qwen3-VL hidden states project to ~96k.
#      Fix: run the projection with fp32 input.
#   2) The residual stream: attention-sink rows grow from ~81k to ~4.3M across the
#      50 DiT blocks. No fixed rescale can cover that range.
#      Fix: keep the residual stream in fp32; branch matmuls (attn/MLP) stay fp16.
#   3) attn out_proj and MLP fc2 outputs exceed fp16 max at some sigmas.
#      Fix: exact linear rescale out = f(x/K) * K. K is a power of two, and the
#      projections are linear, so this is bit-exact — it just shifts the exponent
#      range. K=64 for out_proj; fc2 needs K=256 (values exceed 2M).
#
# Everything here is exact math — no clamping, no approximation. Output matches
# the fp32 path up to normal fp16 rounding in the matmuls themselves.
#
# Install: scripts/install-comfyui-instances.sh copies this file to
# /srv/ai/comfyui/custom_nodes/minimax_h3_fp16_fix.py; enable --fp16-unet per
# instance from the status page. Ported to ComfyUI 0.48 (ADR-0041).
# The patches self-activate only when the H3 model is instantiated with
# dtype=torch.float16; in bf16/fp32 mode this file does nothing.

import torch
import comfy.ldm.minimax.model as mm

K_OUT_PROJ = 64.0
K_FC2 = 256.0  # 32 is insufficient — fc2 outputs exceed 2M at some sigmas

_orig_model_init = mm.MiniMaxH3Model.__init__
_orig_mlp_forward = mm.MLP.forward
_orig_block_forward = mm.DiTBlock.forward


def _patched_init(self, *args, **kwargs):
    _orig_model_init(self, *args, **kwargs)
    if self.dtype != torch.float16:
        return

    # (1) condition_proj: cast input to fp32 so the projection can't overflow.
    cp = self.condition_proj
    orig_cp = cp.forward
    cp.forward = lambda t: orig_cp(t.to(torch.float32))

    # (3a) out_proj: exact power-of-two rescale around the projection.
    for block in self.blocks:
        block._h3_fp16_fix = True
        op = block.attn.out_proj
        orig_op = op.forward

        def _safe_out_proj(t, _f=orig_op):
            return _f((t / K_OUT_PROJ).to(torch.float16)).to(torch.float32).mul_(K_OUT_PROJ)

        op.forward = _safe_out_proj


mm.MiniMaxH3Model.__init__ = _patched_init


# (3b) MLP: SwiGLU pointwise math in fp32, down-proj rescaled by K_FC2.
# Gated on input dtype so bf16/fp32 runs take the original path.
def _patched_mlp_forward(self, x):
    if x.dtype != torch.float16:
        return _orig_mlp_forward(self, x)
    u = self.fc1(x)
    gate, up = u.chunk(2, dim=-1)
    s = torch.nn.functional.silu(gate.to(torch.float32)).mul_(up.to(torch.float32))
    return self.fc2((s / K_FC2).to(torch.float16)).to(torch.float32).mul_(K_FC2)


mm.MLP.forward = _patched_mlp_forward


# (2) fp32 residual stream: x stays fp32 across all 50 blocks; the norm+modulate
# results are cast to fp16 for the attn/MLP branches, and gates accumulate in fp32.
# Works on ComfyUI 0.30.x and 0.48.x: 0.48 passes `attention=` (block-replace
# patches) and chunks the MLP over long sequences by copying back into the fp16
# `h` buffer, which would overflow fc2's >65504 outputs. The chunks go into an
# fp32 buffer here instead.
_MLP_CHUNK = getattr(mm, "MLP_CHUNK_TOKENS", None)


def _patched_block_forward(self, x, t_emb, mod_segments, rope_freqs, transformer_options={}, attention=None):
    if not getattr(self, "_h3_fp16_fix", False):
        kw = {} if attention is None else {"attention": attention}
        return _orig_block_forward(self, x, t_emb, mod_segments, rope_freqs, transformer_options, **kw)
    attention = self.attn if attention is None else attention
    if x.dtype != torch.float32:
        x = x.to(torch.float32)
    shift_msa, scale_msa, gate_msa, shift_mlp, scale_mlp, gate_mlp = self.adaln_proj(t_emb)
    h = mm._mod_scale_shift(self.norm1(x), shift_msa, scale_msa, mod_segments).to(torch.float16)
    att = attention(h, rope_freqs=rope_freqs, transformer_options=transformer_options)
    x = mm._mod_gate(x, gate_msa, att.to(torch.float32), mod_segments)
    h = mm._mod_scale_shift(self.norm2(x), shift_mlp, scale_mlp, mod_segments).to(torch.float16)
    if _MLP_CHUNK is None or h.shape[0] <= _MLP_CHUNK:
        m = self.mlp(h)
    else:
        m = torch.empty(h.shape, dtype=torch.float32, device=h.device)
        for hs, ms in zip(h.tensor_split(2), m.tensor_split(2)):
            ms.copy_(self.mlp(hs))
        del h
    return mm._mod_gate(x, gate_mlp, m, mod_segments)


mm.DiTBlock.forward = _patched_block_forward

NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}

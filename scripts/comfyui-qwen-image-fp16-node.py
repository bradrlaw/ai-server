# Qwen-Image / Qwen-Image-Edit: exact-math fp16 fixes for GPUs without bf16 (Volta/V100).
#
# QwenImage's supported_inference_dtypes is [bf16, fp32], so a V100 falls back to
# fp32 manual-cast (~3-5x slower than native fp16). Forcing --fp16-unet alone gives a
# black image. Measured in fp32 (Qwen-Image-Edit-2509 + Lightning 4-step LoRA), these
# values exceed fp16's max of 65504:
#
#   1) The residual streams: image tokens reach ~3.6e9 and text tokens ~2.4e10
#      across the 60 blocks. No fixed rescale covers that.
#      Fix: keep both streams in fp32. LayerNorm, modulate and gate math run in fp32;
#      the matmuls and attention run in fp16.
#   2) Linear outputs: img fc2 2.6e7, to_add_out 7.7e6, txt fc2 1.2e6, to_out 3.1e5,
#      add_k_proj 1.5e5. Others come close (txt fc1 6.0e4, add_v 4.5e4).
#      Fix: exact power-of-two rescale. Each linear computes W(x/K) + b/K in fp16 and
#      the result is multiplied by K in fp32. These layers have biases, so the bias
#      is divided by K too. Dividing by a power of two only shifts the exponent, so
#      the results match the fp32 path up to normal fp16 matmul rounding.
#      K is about 8-16x above the measured maxima. Each model call records (without a
#      GPU sync) whether any fp16 result overflowed, and if one did, that step is
#      recomputed with every K multiplied by 256, then by 65536.
#   3) q/k RMSNorm runs in fp32 (k reaches 1.5e5 before the norm). Attention values
#      stay scaled by 1/K_QKV through attention, which is linear in v, and are scaled
#      back afterwards. attn1_patch hooks therefore see v divided by K_QKV.
#
# No clamping and no approximation. Memory: dynamic VRAM leaves only ~1 GB free
# for activations on a warm 32 GB card, so each weight is cast once per call
# (ComfyUI's CastBiasWeightContext). The FFN keeps its hidden layer in fp16, the
# same size as the unpatched model, and only the fp32 GELU input is chunked.
#
# Install: scripts/install-comfyui-instances.sh copies this file to
# /srv/ai/comfyui/custom_nodes/qwen_image_fp16_fix.py. Turn on --fp16-unet per
# instance from the status page. The patches only activate when the QwenImage model
# is built with dtype=torch.float16. In bf16/fp32 mode this file does nothing.

import contextlib
import logging

import torch
import torch.nn.functional as F

import comfy.ldm.qwen_image.model as qm
import comfy.ops

F16 = torch.float16
F32 = torch.float32

# Power-of-two output scales, about 8-16x above the fp32 maxima.
K_QKV = 32.0
K_OUT = 64.0
K_ADD_OUT = 1024.0
K_FC1 = 16.0
K_IMG_FC2 = 4096.0
K_TXT_FC2 = 256.0
K_MOD = 1.0
RETRY_BOOSTS = (256.0, 65536.0)
FFN_CHUNK_TOKENS = 2048


class _State:
    boost = 1.0
    overflow = None


_state = _State()


def _note_overflow(y):
    flag = torch.isinf(y).any()
    _state.overflow = flag if _state.overflow is None else _state.overflow | flag


def _cast(module, like):
    # Yields the module's (weight, bias) cast for `like`, the same way the module's
    # own forward would. ComfyUI-GGUF layers dequantize through their own
    # cast_bias_weight; everything else goes through ComfyUI's cast context.
    comfy.ops.run_every_op()
    is_ggml = getattr(module, "is_ggml_quantized", None)
    if is_ggml is not None and is_ggml():
        return contextlib.nullcontext(module.cast_bias_weight(like))
    return comfy.ops.CastBiasWeightContext(module, like, offloadable=True)


def _apply(weight, bias, x16, k):
    # x16 already holds x / k; returns (W x + b) / k in fp16.
    y = F.linear(x16, weight, None if bias is None else bias / k)
    _note_overflow(y)
    return y


def _linear16(module, x16, x_scale, k):
    # x16 holds x / x_scale in fp16. Returns (module(x) / k) in fp16 and the k used.
    k = k * _state.boost
    if x_scale != k:
        x16 = x16 * (x_scale / k)
    with _cast(module, x16) as (weight, bias):
        return _apply(weight, bias, x16, k), k


def _linear32(module, x, k):
    y, k = _linear16(module, (x / (k * _state.boost)).to(F16), k * _state.boost, k)
    return y.float().mul_(k)


def _rms_norm(norm, x):
    eps = norm.eps if norm.eps is not None else torch.finfo(F32).eps
    y = x * torch.rsqrt(x.pow(2).mean(-1, keepdim=True) + eps)
    if norm.weight is None:
        return y.to(F16)
    with _cast(norm, y) as (weight, _bias):
        return y.mul_(weight.float()).to(F16)


def _feed_forward(ff, x, k_fc2):
    gelu = ff.net[0]
    fc2 = ff.net[2]
    k_fc1 = K_FC1 * _state.boost
    k_fc2 = k_fc2 * _state.boost
    x16 = (x / k_fc1).to(F16)
    h16 = torch.empty(x.shape[:-1] + (gelu.proj.out_features,), dtype=F16, device=x.device)
    with _cast(gelu.proj, x16) as (weight, bias):
        for x_chunk, h_chunk in zip(x16.split(FFN_CHUNK_TOKENS, dim=1), h16.split(FFN_CHUNK_TOKENS, dim=1)):
            y = _apply(weight, bias, x_chunk, k_fc1).float().mul_(k_fc1)
            h_chunk.copy_(F.gelu(y, approximate=gelu.approximate).div_(k_fc2))
            del y
    del x16
    with _cast(fc2, h16) as (weight, bias):
        out = _apply(weight, bias, h16, k_fc2)
    del h16
    return out.float().mul_(k_fc2)


_orig_model_init = qm.QwenImageTransformer2DModel.__init__
_orig_model_forward = qm.QwenImageTransformer2DModel._forward
_orig_block_forward = qm.QwenImageTransformerBlock.forward
_orig_attn_forward = qm.Attention.forward
_orig_last_forward = qm.LastLayer.forward


def _patched_init(self, *args, **kwargs):
    _orig_model_init(self, *args, **kwargs)
    if self.dtype != F16:
        return
    self._qwen_fp16_fix = True
    for block in self.transformer_blocks:
        block._qwen_fp16_fix = True
        block.attn._qwen_fp16_fix = True
    if hasattr(self, "norm_out"):
        self.norm_out._qwen_fp16_fix = True


def _patched_model_forward(self, *args, **kwargs):
    if not getattr(self, "_qwen_fp16_fix", False):
        return _orig_model_forward(self, *args, **kwargs)
    _state.boost = 1.0
    _state.overflow = None
    try:
        out = _orig_model_forward(self, *args, **kwargs)
        for boost in RETRY_BOOSTS:
            if _state.overflow is None or not bool(_state.overflow):
                return out
            logging.warning("qwen_image_fp16_fix: fp16 overflow, recomputing this step with %gx larger scales", boost)
            _state.boost = boost
            _state.overflow = None
            out = _orig_model_forward(self, *args, **kwargs)
        if _state.overflow is not None and bool(_state.overflow):
            logging.warning("qwen_image_fp16_fix: fp16 overflow persists after rescaling; output may be wrong")
        return out
    finally:
        _state.boost = 1.0
        _state.overflow = None


def _patched_attn_forward(self, hidden_states, encoder_hidden_states=None, encoder_hidden_states_mask=None,
                          attention_mask=None, image_rotary_emb=None, transformer_options={}):
    if not getattr(self, "_qwen_fp16_fix", False):
        return _orig_attn_forward(self, hidden_states, encoder_hidden_states, encoder_hidden_states_mask,
                                  attention_mask, image_rotary_emb, transformer_options)
    batch_size = hidden_states.shape[0]
    seq_img = hidden_states.shape[1]
    seq_txt = encoder_hidden_states.shape[1]

    transformer_patches = transformer_options.get("patches", {})
    extra_options = transformer_options.copy()

    k = K_QKV * _state.boost

    def heads(t, seq):
        return t.view(batch_size, seq, self.heads, -1).transpose(1, 2)

    def qk(module, norm, x16, seq):
        y, k_used = _linear16(module, x16, k, K_QKV)
        return _rms_norm(norm, heads(y.float().mul_(k_used), seq)).contiguous()

    def v(module, x16, seq):
        y, k_used = _linear16(module, x16, k, K_QKV)
        return heads(y, seq), k_used

    img16 = (hidden_states / k).to(F16)
    img_query = qk(self.to_q, self.norm_q, img16, seq_img)
    img_key = qk(self.to_k, self.norm_k, img16, seq_img)
    img_value, k_v = v(self.to_v, img16, seq_img)
    del img16

    txt16 = (encoder_hidden_states / k).to(F16)
    txt_query = qk(self.add_q_proj, self.norm_added_q, txt16, seq_txt)
    txt_key = qk(self.add_k_proj, self.norm_added_k, txt16, seq_txt)
    txt_value, _ = v(self.add_v_proj, txt16, seq_txt)
    del txt16

    joint_query = torch.cat([txt_query, img_query], dim=2)
    joint_key = torch.cat([txt_key, img_key], dim=2)
    joint_value = torch.cat([txt_value, img_value], dim=2)
    del img_query, img_key, img_value, txt_query, txt_key, txt_value

    if encoder_hidden_states_mask is not None:
        attn_mask = torch.zeros((batch_size, 1, seq_txt + seq_img), dtype=F16, device=hidden_states.device)
        attn_mask[:, 0, :seq_txt] = encoder_hidden_states_mask
    else:
        attn_mask = None

    extra_options["img_slice"] = [seq_txt, joint_query.shape[2]]
    if "attn1_patch" in transformer_patches:
        for p in transformer_patches["attn1_patch"]:
            out = p(joint_query, joint_key, joint_value, pe=image_rotary_emb, attn_mask=encoder_hidden_states_mask, extra_options=extra_options)
            joint_query, joint_key, joint_value, image_rotary_emb, encoder_hidden_states_mask = out.get("q", joint_query), out.get("k", joint_key), out.get("v", joint_value), out.get("pe", image_rotary_emb), out.get("attn_mask", encoder_hidden_states_mask)

    joint_query = qm.AttentionTensorContainer(qm.apply_rope1(joint_query, image_rotary_emb))
    joint_key = qm.AttentionTensorContainer(qm.apply_rope1(joint_key, image_rotary_emb))
    joint_value = qm.AttentionTensorContainer(joint_value)

    # joint_hidden_states holds the attention output divided by k_v (fp16).
    joint_hidden_states = qm.optimized_attention_masked(joint_query, joint_key, joint_value, self.heads,
                                                        attn_mask, transformer_options=transformer_options,
                                                        skip_reshape=True, preferred_attention=self.comfy_attention)
    del joint_query, joint_key, joint_value

    img_out, k_img = _linear16(self.to_out[0], joint_hidden_states[:, seq_txt:, :], k_v, K_OUT)
    txt_out, k_txt = _linear16(self.to_add_out, joint_hidden_states[:, :seq_txt, :], k_v, K_ADD_OUT)
    return img_out.float().mul_(k_img), txt_out.float().mul_(k_txt)


def _patched_block_forward(self, hidden_states, encoder_hidden_states, encoder_hidden_states_mask, temb,
                           image_rotary_emb=None, timestep_zero_index=None, transformer_options={}):
    if not getattr(self, "_qwen_fp16_fix", False):
        return _orig_block_forward(self, hidden_states, encoder_hidden_states, encoder_hidden_states_mask, temb,
                                   image_rotary_emb, timestep_zero_index, transformer_options)
    hidden_states = hidden_states.float()
    encoder_hidden_states = encoder_hidden_states.float()

    img_mod_params = _linear32(self.img_mod[1], F.silu(temb.float()), K_MOD)
    if timestep_zero_index is not None:
        temb = temb.chunk(2, dim=0)[0]
    txt_mod_params = _linear32(self.txt_mod[1], F.silu(temb.float()), K_MOD)
    img_mod1, img_mod2 = img_mod_params.chunk(2, dim=-1)
    txt_mod1, txt_mod2 = txt_mod_params.chunk(2, dim=-1)

    img_modulated, img_gate1 = self._modulate(self.img_norm1(hidden_states), img_mod1, timestep_zero_index)
    txt_modulated, txt_gate1 = self._modulate(self.txt_norm1(encoder_hidden_states), txt_mod1)
    img_attn_output, txt_attn_output = self.attn(
        hidden_states=img_modulated,
        encoder_hidden_states=txt_modulated,
        encoder_hidden_states_mask=encoder_hidden_states_mask,
        image_rotary_emb=image_rotary_emb,
        transformer_options=transformer_options,
    )
    del img_modulated, txt_modulated

    hidden_states = self._apply_gate(img_attn_output, hidden_states, img_gate1, timestep_zero_index)
    encoder_hidden_states = torch.addcmul(encoder_hidden_states, txt_gate1, txt_attn_output)
    del img_attn_output, txt_attn_output, img_gate1, txt_gate1

    img_modulated2, img_gate2 = self._modulate(self.img_norm2(hidden_states), img_mod2, timestep_zero_index)
    img_mlp = _feed_forward(self.img_mlp, img_modulated2, K_IMG_FC2)
    del img_modulated2
    hidden_states = self._apply_gate(img_mlp, hidden_states, img_gate2, timestep_zero_index)
    del img_mlp

    txt_modulated2, txt_gate2 = self._modulate(self.txt_norm2(encoder_hidden_states), txt_mod2)
    txt_mlp = _feed_forward(self.txt_mlp, txt_modulated2, K_TXT_FC2)
    del txt_modulated2
    encoder_hidden_states = torch.addcmul(encoder_hidden_states, txt_gate2, txt_mlp)
    return encoder_hidden_states, hidden_states


# The final norm sees the fp32 residual; its output is small (~35), so proj_out runs in fp16.
def _patched_last_forward(self, x, conditioning_embedding):
    if not getattr(self, "_qwen_fp16_fix", False):
        return _orig_last_forward(self, x, conditioning_embedding)
    emb = _linear32(self.linear, self.silu(conditioning_embedding.float()), K_MOD)
    scale, shift = torch.chunk(emb, 2, dim=1)
    return torch.addcmul(shift[:, None, :], self.norm(x.float()), (1 + scale)[:, None, :]).to(F16)


qm.QwenImageTransformer2DModel.__init__ = _patched_init
qm.QwenImageTransformer2DModel._forward = _patched_model_forward
qm.QwenImageTransformerBlock.forward = _patched_block_forward
qm.Attention.forward = _patched_attn_forward
qm.LastLayer.forward = _patched_last_forward

NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}

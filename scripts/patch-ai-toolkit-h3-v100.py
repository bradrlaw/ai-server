#!/usr/bin/env python3
"""Make MiniMax-H3 LoRA training run on the V100s, in bf16 and fp16 (ADR-0056).

ai-toolkit trains H3 from Comfy-Org's pre-quantized int8 ConvRot checkpoints, and stock
H3 training fails on sm_70 in both dtypes:

  A. bf16 crashes on step 0: ConvRot's fused Triton kernels (activation quant, int8
     epilogue, GEMV) compile bf16 loads/stores, and ptxas rejects them below sm_80
     ("Feature '.bf16' requires .target sm_80 or higher"). The file already has torch
     fallbacks for these kernels (used when Triton is missing). Fix: bf16 tensors on
     pre-sm_80 CUDA cards take those fallbacks; fp16/fp32 and sm_80+ keep Triton.
     (toolkit/util/convrot_quant.py)
  B. fp16 gives a NaN loss on step 0 (the trainer then backpropagates a zero loss, and the
     fp16 loss-scaling patch has no gradients to step). Three places exceed fp16's 65504,
     the same ones scripts/comfyui-minimax-h3-fp16-node.py fixes for inference (ADR-0041):
       1) condition_proj: Qwen3-VL states project to ~96k. Fix: run it in fp32 (it is
          unquantized and never a LoRA target), like the AdaLN projections already are.
       2) the residual stream grows to ~4.3M over the blocks. Fix: keep it, the AdaLN
          modulation and the gated adds in fp32 (token refiner + DiT blocks); attention
          and MLP inputs are cast back to fp16, so every matmul still runs in fp16.
       3) attn out_proj and MLP fc2 outputs exceed 65504. Fix: out = f(x / K) * K with a
          power-of-two K (64 / 256), exact for these bias-free linears and their LoRAs;
          the SwiGLU product is formed in fp32 first.
     (extensions_built_in/diffusion_models/minimax_h3/src/transformer.py)
     fp16 training also needs the loss scaling from patch-ai-toolkit-krea2-fp16.py.

B only activates when the H3 block weights are fp16, A only for bf16 on pre-sm_80 cards;
everything else runs the stock code. Text anchors on the pinned upstream (AITK_REF in
install-ai-toolkit.sh), applied after patch-ai-toolkit-torch26.py. Idempotent (a marker
comment). If an anchor is missing on a newer upstream it changes nothing and exits 2.
`--check` exits 1 if the patch is not applied.

Usage: patch-ai-toolkit-h3-v100.py [--check] [REPO]   (default /srv/ai/ai-toolkit)
"""
import pathlib
import sys

CONVROT = "toolkit/util/convrot_quant.py"
H3 = "extensions_built_in/diffusion_models/minimax_h3/src/transformer.py"
MARKER = "# aiserver H3 V100 patch (ADR-0056)"

# (old, new, expected count); applied in order, all-or-nothing per file
CONVROT_EDITS = [
    (
        "def quantize_int8_rows_fused(x: torch.Tensor, qmax: int = 127):\n",
        f"{MARKER}: Triton's bf16 PTX needs sm_80+ (\"Feature '.bf16'\n"
        "# requires .target sm_80\"), so bf16 tensors on older cards take the torch fallbacks.\n"
        "_TRITON_BF16_CACHE = {}\n"
        "\n"
        "\n"
        "def _triton_dtype_ok(t: torch.Tensor, dtype=None) -> bool:\n"
        "    if (dtype or t.dtype) != torch.bfloat16 or not t.is_cuda:\n"
        "        return True\n"
        "    idx = t.device.index if t.device.index is not None else torch.cuda.current_device()\n"
        "    if idx not in _TRITON_BF16_CACHE:\n"
        "        _TRITON_BF16_CACHE[idx] = torch.cuda.get_device_capability(idx) >= (8, 0)\n"
        "    return _TRITON_BF16_CACHE[idx]\n"
        "\n"
        "\n"
        "def quantize_int8_rows_fused(x: torch.Tensor, qmax: int = 127):\n",
        1,
    ),
    (
        "    if not (_triton_available() and x.is_cuda):\n",
        "    if not (_triton_available() and x.is_cuda and _triton_dtype_ok(x)):\n",
        1,
    ),
    (
        "    if _triton_available() and x.is_cuda:\n",
        "    if _triton_available() and x.is_cuda and _triton_dtype_ok(x):\n",
        1,
    ),
    (
        "    if _triton_available() and i32.is_cuda:\n",
        "    if _triton_available() and i32.is_cuda and _triton_dtype_ok(i32, out_dtype):\n",
        1,
    ),
    (
        "        if m <= FUSED_GEMV_MAX_M and x.is_cuda and _triton_available():\n",
        "        if m <= FUSED_GEMV_MAX_M and x.is_cuda and _triton_available() and _triton_dtype_ok(x):\n",
        1,
    ),
]

H3_EDITS = [
    (
        "class MiniMaxH3Attention(nn.Module):\n",
        f"{MARKER}: fp16 overflow fixes, active only when the\n"
        "# block weights are fp16. K is a power of two, so the rescale is exact.\n"
        "_H3_K_OUT_PROJ = 64.0\n"
        "_H3_K_FC2 = 256.0  # fc2 outputs exceed 2M at some sigmas\n"
        "\n"
        "\n"
        "def _h3_fp16_proj(linear, t, k):\n"
        "    \"\"\"linear(t) for a bias-free projection whose fp16 output can exceed 65504: run it\n"
        "    on t / k and scale back in fp32. Calls the module, so LoRA hooks still apply.\"\"\"\n"
        "    return linear((t / k).to(torch.float16)).float() * k\n"
        "\n"
        "\n"
        "class MiniMaxH3Attention(nn.Module):\n",
        1,
    ),
    (
        "        self.to_gate_compress = (\n"
        "            nn.Linear(hidden, inner, bias=False) if gate_compress else None\n"
        "        )\n",
        "        self.to_gate_compress = (\n"
        "            nn.Linear(hidden, inner, bias=False) if gate_compress else None\n"
        "        )\n"
        "\n"
        f"    {MARKER}: returns fp32 for fp16 input\n"
        "    def _out(self, out: torch.Tensor) -> torch.Tensor:\n"
        "        if out.dtype == torch.float16:\n"
        "            return _h3_fp16_proj(self.out_proj, out, _H3_K_OUT_PROJ)\n"
        "        return self.out_proj(out)\n",
        1,
    ),
    (
        "            return self.out_proj(out.reshape(b, s, -1))\n",
        "            return self._out(out.reshape(b, s, -1))\n",
        1,
    ),
    (
        "        out = out.transpose(1, 2).reshape(b, s, -1)\n"
        "        return self.out_proj(out)\n",
        "        out = out.transpose(1, 2).reshape(b, s, -1)\n"
        "        return self._out(out)\n",
        1,
    ),
    (
        "        gate, up = self.fc1(x).chunk(2, dim=-1)\n"
        "        return self.fc2(F.silu(gate) * up)\n",
        "        gate, up = self.fc1(x).chunk(2, dim=-1)\n"
        f"        if x.dtype == torch.float16:  {MARKER}\n"
        "            return _h3_fp16_proj(self.fc2, F.silu(gate.float()) * up.float(), _H3_K_FC2)\n"
        "        return self.fc2(F.silu(gate) * up)\n",
        1,
    ),
    (
        "    def forward(self, x: torch.Tensor, attn_mask=None) -> torch.Tensor:\n"
        "        x = x + self.attn(self.norm1(x), attn_mask=attn_mask)\n"
        "        x = x + self.mlp(self.norm2(x))\n"
        "        return x\n",
        "    def forward(self, x: torch.Tensor, attn_mask=None) -> torch.Tensor:\n"
        f"        if self.norm1.weight.dtype == torch.float16:  {MARKER}: fp32 residual\n"
        "            x = x.float()\n"
        "            x = x + self.attn(self.norm1(x).to(torch.float16), attn_mask=attn_mask)\n"
        "            return x + self.mlp(self.norm2(x).to(torch.float16))\n"
        "        x = x + self.attn(self.norm1(x), attn_mask=attn_mask)\n"
        "        x = x + self.mlp(self.norm2(x))\n"
        "        return x\n",
        1,
    ),
    (
        "        dt = x.dtype  # pruned checkpoints store the adaln projections fp16\n"
        "\n"
        "        h = self.norm1(x) * (1.0 + scale_msa[adaln_indices].to(dt)) + shift_msa[\n"
        "            adaln_indices\n"
        "        ].to(dt)\n"
        "        x = x + gate_msa[adaln_indices].to(dt) * self.attn(\n"
        "            h, rotary_emb, attn_mask, vsa\n"
        "        )\n"
        "\n"
        "        h = self.norm2(x) * (1.0 + scale_mlp[adaln_indices].to(dt)) + shift_mlp[\n"
        "            adaln_indices\n"
        "        ].to(dt)\n"
        "        x = x + gate_mlp[adaln_indices].to(dt) * self.mlp(h)\n",
        "        dt = x.dtype  # pruned checkpoints store the adaln projections fp16\n"
        f"        {MARKER}: in fp16 the residual stream grows to ~4.3M\n"
        "        # (fp16 max 65504): keep it, the modulation and the gated adds in fp32; the\n"
        "        # attention / MLP inputs go back to fp16.\n"
        "        lowp = self.norm1.weight.dtype == torch.float16\n"
        "        if lowp:\n"
        "            x = x.float()\n"
        "            dt = torch.float32\n"
        "\n"
        "        def branch(t):\n"
        "            return t.to(torch.float16) if lowp else t\n"
        "\n"
        "        h = self.norm1(x) * (1.0 + scale_msa[adaln_indices].to(dt)) + shift_msa[\n"
        "            adaln_indices\n"
        "        ].to(dt)\n"
        "        x = x + gate_msa[adaln_indices].to(dt) * self.attn(\n"
        "            branch(h), rotary_emb, attn_mask, vsa\n"
        "        )\n"
        "\n"
        "        h = self.norm2(x) * (1.0 + scale_mlp[adaln_indices].to(dt)) + shift_mlp[\n"
        "            adaln_indices\n"
        "        ].to(dt)\n"
        "        x = x + gate_mlp[adaln_indices].to(dt) * self.mlp(branch(h))\n",
        1,
    ),
    (
        "        text_embeds = self.condition_proj(encoder_hidden_states.to(self.dtype))\n",
        f"        if self.dtype == torch.float16:  {MARKER}\n"
        "            # Qwen3-VL states project to ~96k (> fp16 max): run this unquantized,\n"
        "            # never-LoRA'd projection in fp32 on the input's device, like the AdaLN\n"
        "            # projections (its params may be CPU-resident under low_vram).\n"
        "            cp = self.condition_proj\n"
        "            dev = encoder_hidden_states.device\n"
        "            text_embeds = F.linear(\n"
        "                encoder_hidden_states.to(torch.float32),\n"
        "                cp.weight.to(device=dev, dtype=torch.float32),\n"
        "                None if cp.bias is None else cp.bias.to(device=dev, dtype=torch.float32),\n"
        "            )\n"
        "        else:\n"
        "            text_embeds = self.condition_proj(encoder_hidden_states.to(self.dtype))\n",
        1,
    ),
]

TARGETS = {CONVROT: CONVROT_EDITS, H3: H3_EDITS}


def patch_text(text: str, edits) -> str:
    for old, new, count in edits:
        found = text.count(old)
        if found != count:
            raise ValueError(f"anchor found {found}x (expected {count}): {old.splitlines()[0].strip()!r}")
        text = text.replace(old, new)
    return text


def main() -> int:
    args = sys.argv[1:]
    check = "--check" in args
    args = [a for a in args if a != "--check"]
    repo = pathlib.Path(args[0] if args else "/srv/ai/ai-toolkit")
    pending = {}
    for target, edits in TARGETS.items():
        path = repo / target
        text = path.read_text()
        if MARKER in text:
            print(f"already patched: {target}")
            continue
        if check:
            print(f"needs patch: {target}")
            pending[target] = None
            continue
        try:
            new = patch_text(text, edits)
        except ValueError as e:
            print(f"NOT patched ({target} changed upstream?): {e}", file=sys.stderr)
            return 2
        compile(new, str(path), "exec")
        pending[target] = (path, new)
    if check:
        return 1 if pending else 0
    for target, (path, new) in pending.items():  # write only once every file patched cleanly
        path.write_text(new)
        print(f"patched: {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Make Krea 2 LoRA training in fp16 work, and run fast, on the V100s (ADR-0054).

V100 (sm_70) has no bf16 tensor cores: bf16 GEMMs run at ~9 TFLOPS against ~78 in fp16,
so a Krea 2 job with `train.dtype: bf16` takes ~15 s/step and fp16 ~4. Stock ai-toolkit
fp16 has two problems on this card, both in
extensions_built_in/diffusion_models/krea2/src/mmdit.py, and this script fixes both:

  1. NaN steps. The residual stream of the 28 single-stream blocks grows to ~54k, close
     to fp16's 65504 max, and overflows on ~15% of steps ("loss is nan", step skipped).
     Fix: when a block runs in fp16, keep its residual stream (x and the gated adds) in
     fp32. The norms' outputs are cast back to fp16, so every matmul still runs in fp16.
     LastLayer casts its normed input to the modulation dtype so the fp32 stream ends there.
  2. Slow attention. Krea 2 uses grouped-query attention (48 query / 12 KV heads). Torch's
     SDPA runs `enable_gqa` only on the flash / cuDNN kernels (sm_80+), so on sm_70 it
     falls back to the math kernel. Fix: in fp16 on pre-sm_80 CUDA cards, expand the K/V
     heads (repeat_interleave) and call SDPA without enable_gqa, which picks the
     memory-efficient kernel (~3x faster attention).

bf16 / fp32 jobs, and fp16 on sm_80+ cards, run the stock code paths unchanged.

Text anchors on the pinned upstream (AITK_REF in install-ai-toolkit.sh). Idempotent (a
marker comment). If an anchor is missing on a newer upstream it changes nothing and exits 2.
`--check` exits 1 if the patch is not applied.

Usage: patch-ai-toolkit-krea2-fp16.py [--check] [REPO]   (default /srv/ai/ai-toolkit)
"""
import pathlib
import sys

TARGET = "extensions_built_in/diffusion_models/krea2/src/mmdit.py"
MARKER = "# aiserver fp16 patch (ADR-0054)"

# (old, new, expected count); applied in order, all-or-nothing
EDITS = [
    # 2. GQA -> expanded K/V heads on pre-sm_80 cards in fp16
    (
        "    with sdpa_kernel(\n"
        "        [\n"
        "            SDPBackend.CUDNN_ATTENTION,\n",
        f"    {MARKER}: sm_70 has no flash/cuDNN SDPA and the efficient kernel\n"
        "    # can't do enable_gqa, so expand the K/V heads instead of using the math kernel.\n"
        "    if gqa and q.dtype == torch.float16 and _no_gqa_kernel(q):\n"
        "        rep = q.shape[1] // k.shape[1]\n"
        "        k = k.repeat_interleave(rep, dim=1)\n"
        "        v = v.repeat_interleave(rep, dim=1)\n"
        "        gqa = False\n"
        "    with sdpa_kernel(\n"
        "        [\n"
        "            SDPBackend.CUDNN_ATTENTION,\n",
        1,
    ),
    (
        "def attention(\n",
        f"{MARKER}\n"
        "_GQA_KERNEL_CACHE = {}\n"
        "\n"
        "\n"
        "def _no_gqa_kernel(t: Tensor) -> bool:\n"
        "    if not t.is_cuda:\n"
        "        return False\n"
        "    idx = t.device.index if t.device.index is not None else torch.cuda.current_device()\n"
        "    if idx not in _GQA_KERNEL_CACHE:\n"
        "        _GQA_KERNEL_CACHE[idx] = torch.cuda.get_device_capability(idx) < (8, 0)\n"
        "    return _GQA_KERNEL_CACHE[idx]\n"
        "\n"
        "\n"
        "def attention(\n",
        1,
    ),
    # 1. fp32 residual stream in SingleStreamBlock when running in fp16
    (
        "        attn_kwargs = dict(ref_span=ref_span, kv_capture=kv_capture, kv_cache=kv_cache)\n",
        "        attn_kwargs = dict(ref_span=ref_span, kv_capture=kv_capture, kv_cache=kv_cache)\n"
        f"        {MARKER}: in fp16 the residual stream reaches ~54k (fp16 max\n"
        "        # 65504) and overflows, so keep it in fp32; matmul inputs stay fp16.\n"
        "        lowp = (vec[0] if isinstance(vec, tuple) else vec).dtype == torch.float16\n"
        "        if lowp:\n"
        "            x = x.float()\n"
        "        prenorm = (lambda h: self.prenorm(h).half()) if lowp else self.prenorm\n"
        "        postnorm = (lambda h: self.postnorm(h).half()) if lowp else self.postnorm\n",
        1,
    ),
    (
        "            def gate(h, g):\n",
        "            def gate(h, g):\n"
        "                h = h.float() if lowp else h\n",
        1,
    ),
    (
        "                self.attn(mod(self.prenorm(x), 0, 1), freqs, mask, **attn_kwargs), 2\n",
        "                self.attn(mod(prenorm(x), 0, 1), freqs, mask, **attn_kwargs), 2\n",
        1,
    ),
    (
        "            x = x + gate(self.mlp(mod(self.postnorm(x), 3, 4)), 5)\n",
        "            x = x + gate(self.mlp(mod(postnorm(x), 3, 4)), 5)\n",
        1,
    ),
    (
        "        prescale, preshift, pregate, postscale, postshift, postgate = self.mod(vec)\n"
        "        x = x + pregate * self.attn(\n"
        "            (1 + prescale) * self.prenorm(x) + preshift, freqs, mask, **attn_kwargs\n"
        "        )\n"
        "        x = x + postgate * self.mlp((1 + postscale) * self.postnorm(x) + postshift)\n",
        "        prescale, preshift, pregate, postscale, postshift, postgate = self.mod(vec)\n"
        "        if lowp:\n"
        "            pregate, postgate = pregate.float(), postgate.float()\n"
        "        x = x + pregate * self.attn(\n"
        "            (1 + prescale) * prenorm(x) + preshift, freqs, mask, **attn_kwargs\n"
        "        )\n"
        "        x = x + postgate * self.mlp((1 + postscale) * postnorm(x) + postshift)\n",
        1,
    ),
    # LastLayer: end the fp32 stream (no-op for bf16/fp32, where the dtypes already match)
    (
        "        x = (1 + scale) * self.norm(x) + shift\n"
        "        x = self.linear(x)\n",
        f"        x = (1 + scale) * self.norm(x).to(scale.dtype) + shift  {MARKER}\n"
        "        x = self.linear(x)\n",
        1,
    ),
]


def patch_text(text: str) -> str:
    for old, new, count in EDITS:
        found = text.count(old)
        if found != count:
            raise ValueError(f"anchor found {found}x (expected {count}): {old.splitlines()[0].strip()!r}")
        text = text.replace(old, new)
    return text


def main() -> int:
    args = sys.argv[1:]
    check = "--check" in args
    args = [a for a in args if a != "--check"]
    path = pathlib.Path(args[0] if args else "/srv/ai/ai-toolkit") / TARGET
    text = path.read_text()
    if MARKER in text:
        print(f"already patched: {TARGET}")
        return 0
    if check:
        print(f"needs patch: {TARGET}")
        return 1
    try:
        new = patch_text(text)
    except ValueError as e:
        print(f"NOT patched ({TARGET} changed upstream?): {e}", file=sys.stderr)
        return 2
    compile(new, str(path), "exec")
    path.write_text(new)
    print(f"patched: {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

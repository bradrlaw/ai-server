#!/usr/bin/env python3
"""Decode a ComfyUI-quantized text model (asym_w4a8_int8 / int8_tensorwise ConvRot) into plain fp16.

Why (ADR-0057): the V100s (sm_70) get no comfy_kitchen CUDA backend (it needs CUDA 13), so the
eager fallback unpacks every 4-bit weight through fp32 on every generated token. The P-Image prompt
upsampler (w4a8) then generates ~1.6 tok/s; the same weights decoded to fp16 run ~7 tok/s.

Each layer is decoded with comfy_kitchen's own dequantize functions and rotated back to the original
basis, so the fp16 model computes x @ W.T directly. The first layer of each format is checked against
the quantized kernel (w4a8 differs ~1%: that kernel also rounds activations to int8; fp16 does not).

Usage (ComfyUI venv, from /srv/ai/comfyui):
  CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=2 /srv/ai/venvs/comfyui-048/bin/python \
    /srv/ai/scripts/comfyui-dequant-fp16.py SRC.safetensors DST.safetensors [--check-only]
Needs about the fp16 size in free RAM (P-Image upsampler: 19.3 GB).
"""
import argparse
import json
import sys

import torch
from safetensors import safe_open
from safetensors.torch import save_file
from comfy_kitchen.backends.eager import quantization as q8
from comfy_kitchen.backends.eager import w4a8_int8 as w4

AUX = ("comfy_quant", "weight_scale", "weight_s_rel", "weight_s_channel", "weight_codebook",
       "weight_correction")
FP16_MAX = 60000.0


def rel_err(got, ref):
    return ((got - ref).norm() / ref.norm()).item()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--check-only", action="store_true", help="decode and check, write nothing")
    ap.add_argument("--device", default="cuda")
    a = ap.parse_args()

    dev = a.device
    f = safe_open(a.src, "pt", device="cpu")
    keys = set(f.keys())
    quant = {k[: -len("comfy_quant")]: json.loads(bytes(f.get_tensor(k).numpy()).decode())
             for k in keys if k.endswith("comfy_quant")}

    def get(k):
        return f.get_tensor(k).to(dev) if k in keys else None

    out, checked = {}, set()
    for base, cfg in sorted(quant.items()):
        fmt = cfg["format"]
        if fmt == "asym_w4a8_int8":
            args = (get(base + "weight"), get(base + "weight_s_rel"), get(base + "weight_s_channel"),
                    get(base + "weight_codebook"), get(base + "weight_correction"))
            gs, cgs = cfg["group_size"], cfg["convrot_groupsize"]
            wt = w4.dequantize_w4a8_int8_weight(*args, group_size=gs, convrot_groupsize=cgs,
                                                output_dtype=torch.float32)
            tag = fmt
            if tag not in checked:
                x = torch.randn(4, wt.shape[1], device=dev)
                ref = w4.w4a8_int8_linear(x, *args, None, gs, cgs, torch.float32)
                print(f"{tag} {base} rel err vs kernel {rel_err(x @ wt.half().float().T, ref):.2e}")
        elif fmt == "int8_tensorwise":
            qd, sc = get(base + "weight"), get(base + "weight_scale")
            cgs = cfg.get("convrot_groupsize", 0) if cfg.get("convrot") else 0
            wt = q8.dequantize_int8_convrot_weight(qd, sc, cgs) if cgs else q8.dequantize_int8_simple(qd, sc)
            tag = f"{fmt}/{cgs}"
            if tag not in checked:
                x = torch.randn(4, wt.shape[1], device=dev)
                xr = q8._rotate_weight(x, q8._build_hadamard(cgs, device=dev, dtype=torch.float32), cgs) if cgs else x
                ref = xr @ q8.dequantize_int8_simple(qd, sc).T
                print(f"{tag} {base} rel err vs int8 grid {rel_err(x @ wt.half().float().T, ref):.2e}")
        else:
            sys.exit(f"unsupported format {fmt} at {base}")
        checked.add(tag)
        peak = wt.abs().max().item()
        if peak >= FP16_MAX:
            sys.exit(f"{base}: |w| {peak} does not fit fp16")
        out[base + "weight"] = wt.half().cpu()

    if a.check_only:
        return
    for k in sorted(keys):
        if k in out or any(k.endswith(s) and k[: -len(s)] in quant for s in AUX):
            continue
        t = f.get_tensor(k)
        if t.dtype == torch.bfloat16:
            if t.float().abs().max().item() >= FP16_MAX:
                sys.exit(f"{k} does not fit fp16")
            t = t.half()
        out[k] = t
    gb = sum(t.numel() * t.element_size() for t in out.values()) / 1e9
    print(f"{len(out)} tensors, {gb:.1f} GB -> {a.dst}")
    save_file(out, a.dst, metadata={"format": "pt"})


if __name__ == "__main__":
    main()

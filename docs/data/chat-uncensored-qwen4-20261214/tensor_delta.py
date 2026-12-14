#!/usr/bin/env python3
"""Dequantize named tensors from two same-layout GGUFs and report how much they differ.

Usage: PYTHONPATH=src/llama.cpp/gguf-py python tensor_delta.py STOCK CAND NAME [NAME...]
For 3-D expert tensors it also reports how many experts changed.
"""
import sys
import numpy as np
from gguf import GGUFReader
from gguf.quants import dequantize

a, b = GGUFReader(sys.argv[1]), GGUFReader(sys.argv[2])
ta = {t.name: t for t in a.tensors}
tb = {t.name: t for t in b.tensors}
for name in sys.argv[3:]:
    x, y = ta[name], tb[name]
    raw_diff = int(np.count_nonzero(np.asarray(x.data).view(np.uint8) != np.asarray(y.data).view(np.uint8)))
    fx = dequantize(x.data, x.tensor_type).astype(np.float32)
    fy = dequantize(y.data, y.tensor_type).astype(np.float32)
    d = fy - fx
    rel = float(np.linalg.norm(d) / (np.linalg.norm(fx) + 1e-12))
    line = f"{name} type={x.tensor_type.name} shape={tuple(fx.shape)} bytes_diff={raw_diff}/{x.n_bytes} rel_L2={rel:.3e}"
    if fx.ndim == 3:
        per = [float(np.linalg.norm(d[e])) for e in range(fx.shape[0])]
        line += f" experts_changed={sum(p > 0 for p in per)}/{fx.shape[0]}"
    print(line, flush=True)

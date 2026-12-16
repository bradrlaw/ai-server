# ADR-0053: Patch the SeedVR2 VAE to keep each conv3d under 2^31 elements

- **Status:** Accepted
- **Date:** 2026-12-16
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
A SeedVR2 3B video upscale on `comfyui-secure` (idx2) hung. The input was a 70-frame 640x480 clip, resized x2
to 1280x960, through native `VAEEncode`/`VAEDecode`. It held idx2 at 100% for more than 2 hours, and
`/interrupt` could not stop it. The journal showed the pattern:

- the non-tiled encode ran 9 min before it hit OOM, then the tiled retry took 35 s;
- sampling took 21 s;
- the non-tiled decode ran 22 min before OOM, and the tiled decode was still going 85 min later.

Profiling on idx1 traced the time to single `F.conv3d` calls in `comfy/ldm/seedvr/vae.py`. On this stack
(torch 2.8 + cuDNN 9.1, V100 sm_70), a channels-last fp16 conv3d leaves cuDNN's fast kernels once its input
passes 2^31 elements:

| Input (128 ch, 962x1282) | Elements | Time |
|---|---|---|
| 13 frames | 0.96 x 2^31 | 0.23 s |
| 14 frames | 1.03 x 2^31 | > 40 s (killed) |
| 16 frames, chunked into windows | 1.18 x 2^31 | 0.73 s, bit-identical to per-frame |

ComfyUI's VAE already keeps the comfy_kitchen fp16-accumulate conv under 2^30-element views
(`_CK_MAX_VIEW_ELEMENTS`). That path is opt-in, though, and it isn't on here. The cuDNN fallback, used
whenever fp16 accumulation is off, passes the whole slice in one call: a 17-frame slice at 1280x960 is
2.67e9 elements. The memory planner thinks the slice fits in 32 GB, so nothing splits it. Pinned memory
(`--disable-pinned-memory`, ADR-0035) was ruled out: the hang reproduced with it either way.

## Decision
Patch `comfy/ldm/seedvr/vae.py` with `_bounded_conv3d()`, a drop-in `F.conv3d` (no padding, any stride).
It runs the conv in output-frame windows, falling back to output-row bands when one frame window is still
too big, so that no input or output view passes 2^30 elements. The windows are exact, so the output does
not change. It replaces the cuDNN calls in:

- `_ck_conv`;
- `_ck_buffered` (its cuDNN branch);
- `_ck_taps` (the non-kitchen branch);
- `Upsample3D._expand`.

The patch lives at `scripts/patches/comfyui-seedvr2-bounded-conv3d.patch` and applies to ComfyUI v0.48.2
(`d17e3b67`). The unpatched file is kept at `comfyui/backups/vae.py.orig-0.48.2`.

## Consequences
- Positive: the same job, run through the API, now completes in **158 s**: 1280x960, 70/70 frames.
  The non-tiled attempts still OOM, but within 2-5 s instead of 9-22 min, and the tiled fallback then
  runs.
- Negative: this is a local edit to upstream ComfyUI code. A ComfyUI update (git pull, or ComfyUI-Manager's
  "update ComfyUI") overwrites it. Re-apply with
  `git -C /srv/ai/comfyui apply /srv/ai/scripts/patches/comfyui-seedvr2-bounded-conv3d.patch`,
  or drop it if upstream bounds the cuDNN path itself.
- Both ComfyUI instances share the tree, so each picks up the patch on its next restart.
- Follow-ups:
  - The SeedVR2 memory planner still underestimates the non-tiled encode/decode at this size (9
    frames at 1280x960 peaked at 23.5 GiB). Each job wastes a few seconds on the OOM and retry.
  - Recheck the threshold after any torch/cuDNN upgrade; a newer cuDNN may lift it.

## Alternatives considered
- **Workflow-only workaround** (smaller scale, pre-split segments): clunky, and every saved SeedVR2
  workflow and MCP tool would need it.
- **Turning on fp16 accumulation** so the bounded kitchen path runs: it changes numerics for every model
  on the instance, and the kitchen's CUDA backend is disabled here anyway (eager fallback).

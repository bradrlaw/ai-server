# ADR-0041: Upgrade the main ComfyUI tree (open + secure) from v0.30.1 to v0.48.2

- **Status:** Accepted — deployed 2026-12-13 03:20 UTC
- **Date:** 2026-12-13
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
`/srv/ai/comfyui` (served by `comfyui-open` :8188 and `comfyui-secure` :8189) was pinned at
**v0.30.1** because the MiniMax-H3 native-fp16 fix node (`minimax_h3_fp16_fix.py`) patches H3
model internals (ADR-0024). That pin had become a problem:

- **H3 audio.** v0.31.0 (2026-08-08) shipped upstream PR #15243 "Fix sampler issues for audio
  with minimax, support more samplers". It samples video and audio on their own flow
  schedules (video shift ≈12, audio ≈3). On 0.30.1 the H3 Turbo LoRA at 4–8 steps gave the
  owner harsh, blown-out audio. The `comfyui-minimax-h3-turbo` node (v1.2.3) detects the new
  sampler (`ModelSamplingAV` / `audio_shift`) and then defers to it.
- **LoRAs and new nodes.** Several recent LoRAs and node packs expect newer core code. Upstream
  is at v0.48.2.

## Decision
Move the main tree to **v0.48.2**. Stage and test it first, alongside production.

- **Code.** Detached checkout of tag `v0.48.2` in `/srv/ai/comfyui`. Release tags are not on
  `master`, so `master` stays at v0.30.1 as the rollback ref.
- **New venv `/srv/ai/venvs/comfyui-048`.** It has torch **2.8.0+cu128**, which still ships
  sm_70 (see the wheel table in `docs/optional-tools.md`), plus torchvision 0.23 and
  torchaudio 2.8.
  - Built with `python3 -m venv --without-pip` + uv. The ComfyUI requirements and every
    custom-node requirement were installed with a constraints file that pins torch; pip was
    added afterwards for ComfyUI-Manager and `comfyui-snapshot.sh`.
  - Production's locally built `llama-cpp-python` 0.3.40 (CUDA) was copied over the generic
    wheel.
  - The 0.30.1 venv `/srv/ai/venvs/comfyui` is left untouched as the rollback venv.
- **Units.** `comfyui-open.service` and `comfyui-secure.service` now run
  `venvs/comfyui-048/bin/python`. They keep `--disable-pinned-memory` (ADR-0035). This also
  sizes 0.48's comfy-aimdo DynamicVRAM host buffers to 0, unless `--high-ram` is set.
  DynamicVRAM itself stays on: H3, Krea 2 and Z-Image all ran with it on a V100.
- **fp16 fix node, ported and now tracked** as `scripts/comfyui-minimax-h3-fp16-node.py`.
  `install-comfyui-instances.sh` deploys it to `custom_nodes/minimax_h3_fp16_fix.py`.
  H3 still declares only `[bf16, fp32]` inference dtypes in 0.48, so the node is still needed
  for `--fp16-unet` on the V100s. The port covers two 0.48 changes:
  - `DiTBlock.forward` gained an `attention=` argument, used by block-replace patches.
    The port accepts it and forwards it.
  - The MLP is chunked above `MLP_CHUNK_TOKENS` (8192), copying back into the fp16 hidden
    buffer, where fc2's >65504 outputs would overflow. The port writes the chunks to an fp32
    buffer instead.
  - It falls back to the old path when `MLP_CHUNK_TOKENS` is absent, so it still loads on 0.30.x.
- `comfyui-qwen` (its own v0.37.2 tree and venv, ADR-0024) is unchanged.

## Validation (2026-12-12/13)
- **Setup.** Staged worktree `/srv/ai/src/comfyui-0.48` + test user dir, run on idx1 :8191 with
  `--disable-pinned-memory --fp16-unet`. `models` was a symlink to production's, and the custom
  nodes were a copy minus `free_gpu.py`.
- **Imports.** All 21 custom nodes import on 0.48.2 (H3-Multishot 2.7.2, minimax-h3-turbo 1.2.3,
  KJNodes, VHS, GGUF, MultiGPU, WanVideoWrapper, Manager, …).
- **H3 Turbo** (int8 pruned DiT + Turbo LoRA, 832×480, 73 frames, 6 steps), with
  `model weight dtype torch.float16`:
  - 15.2 s/it; 121 s total including model loads.
  - Video: 73/73 frames non-black (mean luma 111), coherent scene.
  - Audio: peak −17 dBFS, RMS −33 dB, no clipping, no NaNs.
- **Krea 2 Turbo bf16** 1024², 12 steps: 40 s including load. **Z-Image Turbo**: 15 s. Both
  rendered from the MCP templates.
- **ComfyUI-Login** (secure gate) on 0.48:
  - Unauthenticated JSON, `POST /prompt` and `/ws` → 401; HTML → 302 `/login`.
  - Session, Bearer and `?token=` → 200; wrong token → 401; logout revokes.
- **`free_gpu` hook.** Every API it uses still exists in 0.48.2: `PromptServer.instance.app`
  middlewares, `prompt_queue.get_tasks_remaining()`, `unload_all_models()`,
  `soft_empty_cache(force=)`, and the `/prompt` + `/api/prompt` routes.
- **MCP templates.** All `config/comfyui-mcp/workflows/*.json` validate against 0.48's
  `object_info`. The one exception is `generate_song`, whose ACE-Step checkpoint was never
  downloaded; that's unrelated to the upgrade.

## Consequences
- Positive: upstream H3 audio dual-schedule sampling (#15243), current LoRA/node support, and
  the H3 fp16 fix is now in git instead of only in the gitignored tree.
- Negative: 0.48 migrates the instance SQLite DBs on first start. A rollback needs the
  pre-swap copies in `/srv/ai/backups/comfyui-v0.30.1-20261211/db-pre-swap/`. (Since 2026-12-25 `/srv/ai/backups`
  is a link to `storage-bulk/backups`; the paths in `RESTORE.txt` still work.)
- Negative: two ComfyUI venvs to keep in step (048 for the main tree, comfyui-qwen). The old
  `venvs/comfyui` remains the default interpreter for some analysis/bench scripts (numpy/scipy)
  and the pxq NCCL paths.
- Negative: the 0.48 log warns that "optimized CUDA ops need pytorch cu130". That is expected:
  cu130 has no sm_70 build. Don't follow the hint.
- Follow-ups:
  - If a workflow OOMs in a VAE decode under DynamicVRAM (as Qwen-Image did on 0.37,
    ADR-0024), add `--disable-dynamic-vram` to that unit.
  - Consider moving `comfyui-qwen` onto this tree later (one tree, one venv).
  - Once 0.48 has been stable for a while, delete the staging worktree and test dirs, and
    eventually the 0.30.1 backup.

## Rollback
`/srv/ai/backups/comfyui-v0.30.1-20261211/RESTORE.txt` covers two paths:
- **Quick:** check out `master` (v0.30.1), restore the DB copies and the old fp16 node, then
  reinstall the units with `venvs/comfyui`.
- **Full:** restore the tree from the tar backup.

## Alternatives considered
- **Stay on 0.30.1 and backport #15243.** Rejected: the sampler change touches core sampling and
  model-sampling code, and the pin would keep growing.
- **Upgrade in place in the existing venv.** Rejected: no clean rollback, and torch must stay on
  a sm_70 wheel while 0.48's requirements would otherwise pull newer packages.
- **A third separate tree like `comfyui-qwen`.** Rejected: H3 is the main workload of the
  open/secure instances, so they need the fix themselves.

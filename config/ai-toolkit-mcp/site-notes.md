# This machine (aiserver)

Read this before planning a training run. Where it differs from the general guide, follow this.

## GPU: one card, chosen by the owner
- Jobs train on **one Tesla V100 32 GB**, either idx1 or idx2. The owner picks which on the
  server's status page. `ai_toolkit_status` shows the current card under `site_status`.
- `gpu_ids` is ignored. Every job you start goes on queue `0`, so your jobs run **one at a
  time**, and the server maps that queue to the chosen card.
- The owner can also run their own jobs from the web UI on either card, so both cards may be
  busy. `site_status` lists the live leases.
- When a job starts, the server unloads the LLM on that card (idx1 = `coding`, idx2 =
  `chat`) and brings it back when the job ends. That LLM may be the one you are running
  on, so **ask the user before starting a job**. Say which card it will use and roughly
  how long it will take.
- If the card can't be freed (a ComfyUI render is running, or something else holds the
  card), the job exits straight away with code 75. Wait and try again later. Don't keep
  requeueing it.

## Volta limits (sm_70, torch 2.6 + cu124)
- There is no native bf16 or fp8. bf16 runs emulated, which is slow. None of the presets
  have been tested here yet, so make the **first run short** (a few hundred steps). Check
  its samples before you queue the long run.
- For weight quantization use `qfloat8` (quanto, weight-only), not `convrot8`. Its int8
  kernels are untested on sm_70.
- FlashAttention-2, xformers and SageAttention are not available. Keep the default SDPA attention.
- 32 GB is plenty for SDXL- and FLUX-class LoRAs with quantization. For the largest models
  (Qwen-Image, Wan 14B, FLUX.2), turn on `low_vram` and quantize the text encoder.
- Don't install or upgrade Python packages. A plain `pip install torch` pulls a wheel with
  no sm_70 kernels, and training stops working.

## Files
- `create_dataset` can only read images from `/srv/ai/ai-toolkit/datasets` and
  `/srv/ai/datasets`. Ask the user to put source images there.
- Training output goes to `/srv/ai/ai-toolkit/output`. Disk space is tight, so set
  `save.max_step_saves_to_keep` low (2-4) and delete failed runs.
- This server shares ai-toolkit's Hugging Face cache, so `create_job` reuses weights that
  are already downloaded (see `using_hf_cache`). Prefer a model that is already cached
  over one that needs a new multi-GB download.

# ADR-0048: llama-swap asks an idle ComfyUI to release its card before loading a model

- **Status:** Accepted
- **Date:** 2026-12-14
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- Each ComfyUI instance keeps its models in VRAM for `FREE_GPU_IDLE_SECS` (300 s) after a render, then
  releases them and warms its daily model back (`coding` on idx1, `chat` on idx2). See "Idle watchdog" in
  `docs/server-setup.md` and [ADR-0013](0013-dual-comfyui-instances.md).
- An LLM requested on that card inside the window crashes on load (out of memory) about 2.5 s after starting,
  so the client gets HTTP 500. LiteLLM retries, and each retry crashes the same way.
- Seen 2026-12-14 04:02 UTC: Krea2 renders on both instances left 25 GB on idx1 and 29 GB on idx2. "hi" to
  `chat-uncensored` from Open WebUI failed about 15 times until the window ended. The same happens to
  `coding`, `chat`, `big` and `flash`.

## Decision
- **`scripts/gpu-preflight.py`** wraps every llama-swap launch: the `llama-server` macro, and `flash`'s
  Strata command with `--gpus 1,2`.
  - It finds ComfyUI processes holding more than 1 GiB on the model's cards (`CUDA_VISIBLE_DEVICES`,
    `nvidia-smi`). Instances running the new hook drop a `gpu<N>.hook.<pid>` marker and are always asked, even at
    the ~420 MiB an idle instance keeps, because a render may have just been submitted.
  - If there are none, it execs the server straight away. This costs about 0.1 s per load.
  - Otherwise it writes `/srv/ai/var/free-gpu/gpu<N>.request` and waits up to 30 s.
- **The free_gpu hook** (`scripts/comfyui-free-gpu-node.py`, in all three ComfyUI instances) polls that
  file every second:
  - **Idle:** it unloads its models and empties the CUDA cache. It also cancels the warm-up of its daily
    model it owed, which would otherwise evict the model just loaded. It acks `released`.
  - **Render queued, running, or still freeing the card:** it keeps everything and acks `busy`. The
    preflight then exits 75 with a clear log line, so the load fails fast instead of crashing the render
    (still HTTP 500 to the client).
- **Fails open:** if `nvidia-smi` fails, the check errors, or no instance answers within 30 s (for example
  ComfyUI still running the old hook), it loads anyway, which is the old behaviour.
- `exec` keeps the PID, so llama-swap's stop signal still reaches the real server.
- A file is used rather than ComfyUI's `/free` endpoint because `comfyui-secure` sits behind a login. All
  processes involved run as `brad`, and the directory is mode 0700.

## Consequences
- An LLM requested during the 5-minute hold now loads after about 1–2 s of release, instead of failing
  for up to 5 minutes.
- An LLM requested during a render still fails, but no longer risks crashing the render by allocating
  VRAM under it.
- **Deploying hook changes needs a ComfyUI restart** (owner, sudo): `install-comfyui-instances.sh` copies the
  hook, or install it by hand and restart the units.
- **Not covered:** the `comfyui-qwen` card-mate rule (ADR-0024) still has `comfyui-open` warm `coding` once
  `comfyui-qwen` stops, which can evict another idx1 model loaded in the meantime.
- **Tests:** an offline harness (stub ComfyUI, fake `nvidia-smi`) covers 40 cases plus mutants. It lives in
  the session files, not the repo.
- **Rollback:** set the macro back to the bare llama-server path and drop the `flash` prefix. The hook's
  request loop does nothing without requests.

## Live verification (2026-12-14)
The owner restarted `comfyui-open` and `comfyui-secure` with the new hook at 04:31Z. Each wrote its marker
(`gpu1.hook.<pid>`, `gpu2.hook.<pid>`). The test used a 40-step 1024² Z-Image render on `comfyui-open`
(idx1) and the request `chat-uncensored` "hi" sent to `:9090`.
- **Mid-render:** the preflight asked, the hook acked `busy`, and the request failed with HTTP 500 after
  0.5 s. The render was unaffected.
- **Hold window:** after the render, ComfyUI held 20.1 GB on idx1. The hook logged "released the card for
  …" about 1 s after the request, and `chat-uncensored` answered with HTTP 200 in 14.3 s, including the
  cold load. Before this change, that request failed for up to 5 minutes.
- **After the idle window:** the watchdog did not warm `coding` back over the loaded model, because the
  restore was cleared.

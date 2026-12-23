# ADR-0052: GPU lease for ai-toolkit training + ai-toolkit MCP bridge

- **Status:** Accepted
- **Date:** 2026-12-16
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- The owner wants an agent to drive LoRA training in ai-toolkit (`:8675`): build datasets, write
  configs, start jobs, watch loss and samples.
- Training needs a whole V100. Every V100 is normally busy: `coding` on idx1, `chat` on idx2, and
  the ComfyUI instances load onto them between renders. Nothing reserved a card for a process that
  isn't llama-swap or ComfyUI. A training job started on a busy card just OOMs, and a model that
  llama-swap loaded onto a card mid-run would kill the job.
- ai-toolkit's UI starts each job as a detached `python run.py <config>` with
  `CUDA_VISIBLE_DEVICES=<gpu_ids>`, on one queue per `gpu_ids` value. The agent can't know which
  card is free, and the owner wants to decide that, not the agent.
- The owner's design: "default the ui to always on, add a stop / start button and toggle between
  idx 1 and idx 2". The UI holds no GPU while idle, so it can stay up all the time.
- Upstream MCP options (checked 2026-12-16): griptape's `ai-toolkit-mcp` covers the UI's API well
  (datasets, captions, job create/update/start/stop, logs, loss, samples, a training guide). It has
  no notion of a shared machine: any path can be uploaded, `gpu_ids` comes from the agent, and it
  only speaks stdio.

## Decision
- **GPU lease** (`scripts/gpu_lease.py`): `/srv/ai/var/gpu-lease/gpu<N>.json`, created `O_EXCL`
  (mode 0600). A lease is live while its pid with the same `/proc` start time exists, so a crashed
  holder never blocks a card.
  - `acquire` writes the lease first, so new loads are refused from then on. It then unloads the
    llama-swap models on that card, asks ComfyUI to let go (ADR-0048 release request), and waits
    until VRAM is nearly empty (`GPU_LEASE_FREE_MB` 1500, `GPU_LEASE_WAIT_SECS` 120). On failure it
    removes the lease, re-warms the card and refuses the job.
  - `release` (or the sweep, when the holder died) re-warms what normally lives there
    (`GPU_LEASE_RESTORE`, `1=coding,2=chat`). Only idx1/idx2 can be leased (`GPU_LEASE_ALLOWED`).
  - The lease is honoured by `gpu-preflight.py`, which every llama-swap launch already goes through
    (exit 75 names the holder), by the ComfyUI free_gpu hook (a prompt on a leased card gets HTTP
    503 `gpu_reserved`, and the idle watchdog won't warm onto it), and by the Flash A/B harness
    preflight.
- **ai-toolkit hook** (`scripts/ai-toolkit-sitecustomize/sitecustomize.py`, put on `PYTHONPATH` by
  `ai-toolkit-ui.service`). In the toolkit venv only, for `run.py` jobs and `ui_scripts` that use a
  GPU:
  - pins the process to the card in `/srv/ai/var/ai-toolkit/gpu` (`CUDA_VISIBLE_DEVICES`, and the
    config's `gpu_ids` are rewritten to match);
  - takes the lease;
  - starts a detached watcher that releases the lease the moment the job dies, SIGKILL included.
  If the lease can't be had, the job exits 75 before torch loads.
- **Status page** (server-status, ADR-0027 sign-in). The Services row "AI Toolkit" gets:
  - Start/Stop. It asks for confirmation while a job trains, because stopping the unit kills the job.
  - An idx1/idx2 training-GPU selector (`POST /actions/aitk-gpu`). It is locked while a job holds a
    lease and shows which LLM a job will pause.
  - A "training on idxN" pill.
  Quiet hours leave `ai-toolkit-ui` running (`QUIET_KEEP_MANAGED`). A sweeper thread clears dead
  leases every 60 s and re-warms their cards.
- **MCP bridge**: our fork `bradrlaw/griptape-nodes-library-ai-toolkit-mcp`, branch `aiserver`,
  built by `scripts/setup-ai-toolkit-mcp.sh` at a pinned commit into `venvs/ai-toolkit-mcp`. It
  runs as `ai-toolkit-mcp.service` on `:9002`. Every addition is an opt-in environment knob, so
  the fork stays upstreamable:
  - streamable-http transport with a `Host` allowlist (`AI_TOOLKIT_MCP_TRANSPORT/HOST/PORT/ALLOWED_HOSTS`);
  - `AI_TOOLKIT_MCP_ALLOWED_PATHS`: `create_dataset` reads only from `/srv/ai/ai-toolkit/datasets`
    and `/srv/ai/datasets` (owner's choice). Paths are resolved first, so `..` and symlinks can't escape;
  - `AI_TOOLKIT_MCP_GPU_IDS=0`: every job on one queue, so jobs serialize and the hook picks the card;
  - `AI_TOOLKIT_MCP_STATUS_CMD` (`scripts/ai-toolkit-site-status.py`): `ai_toolkit_status` gains
    `site_status`, which gives the training card, the LLM a job pauses and the live leases;
  - `AI_TOOLKIT_MCP_SITE_NOTES` (`config/ai-toolkit-mcp/site-notes.md`): `training_guide('site')`
    explains the GPU rules, the Volta limits (no bf16/fp8, use `qfloat8`, short first run), the
    folders and disk space. The server instructions tell agents to read it first and to ask
    before starting a job.
- **Access**: the same lockdown as the secure ComfyUI bridge (ADR-0026), because the bridge injects
  `AI_TOOLKIT_AUTH` (`EnvironmentFile=ai-toolkit/ui.env`) and can occupy a V100 for hours.
  - The unit admits only localhost and the internal `mcp-secure` network (mcpo).
  - `IPAddressDeny=any`: the bridge needs nothing beyond ai-toolkit on localhost.
  - mcpo reaches it at `172.31.250.1:9002`; `9002` is added to the ADR-0028 container→host port list.
  - In Open WebUI the `ai-toolkit` tool server is admin-only.
  - `scripts/verify-mcp-lockdown.sh --section aitk` checks all of this.

## Consequences
- A training job takes one V100's LLM offline for its whole run (idx2 by default, so `chat`).
  Requests for that model fail at preflight with a message that names the lease. Nothing falls back
  to another model automatically. `llama-swap-mode.py set …` and quiet-hours re-warming hit the
  same refusal for that card. The mode switch reports that model as not warmed and warms the rest.
- Only one job at a time. A second job queues in ai-toolkit and starts when the first ends.
- Stopping `ai-toolkit-ui` kills running jobs (`KillMode=mixed`). The watcher dies with them, so
  the status service's sweeper (60 s) frees and re-warms the card.
- The hook shadows Ubuntu's apport `sitecustomize` inside the toolkit venv only. That is harmless.
- Upstream updates to the MCP server come in by rebasing `aiserver` and bumping `AITK_MCP_REF`.
- Not yet measured: real LoRA runs on sm_70 (bf16 emulation speed, quanto `qfloat8`). The site
  notes tell agents to start with a short run.

## Alternatives considered
- **Agent picks `gpu_ids`.** Rejected: the agent can't see what the owner is using, and separate
  queues per card would let two jobs run at once.
- **Keep the UI stopped and start it per job.** Rejected by the owner: the UI holds no GPU while
  idle, and a GPU toggle is simpler than service juggling.
- **Lease only in the MCP bridge.** Rejected: jobs started from the web UI would bypass it. The hook
  covers both paths.
- **Writing our own MCP server.** Rejected: griptape's covers the API and the training knowledge
  well. Six small, optional knobs in a fork are less to maintain.

## Addendum 2026-12-22: one job per card from the web UI
- The owner wants a second LoRA job training on the other V100 while the first one runs. The
  single card file made that impossible: every job went to the status-page card, which was
  already leased, so the new job exited 75.
- The hook now honours the job's own `gpu_ids` when it is exactly one leasable card (`1` or `2`).
  The web UI passes it as `CUDA_VISIBLE_DEVICES` with `CUDA_DEVICE_ORDER=PCI_BUS_ID`, so its 1 and 2
  are idx1 and idx2. Each card has its own ai-toolkit queue, so the owner can run one job per card.
- Everything else (`0`, multi-GPU lists, unset) still goes to the status-page card. The MCP bridge
  always uses `0` (`AI_TOOLKIT_MCP_GPU_IDS=0`), so agent jobs are unchanged: one at a time, on the
  card the owner picked. They exit 75 if a UI job holds that card.
- The job log names the source: `training GPU is idxN (from the gpu_ids)` or `(from the status page)`.
- The lease is unchanged, so two jobs can never share a card. While both V100s train, `coding` and
  `chat` are both offline and only `small` (idx0) answers.
- The status-page selector is still locked while any ai-toolkit lease is live. It now only picks
  the card for agent jobs and UI jobs left on GPU 0.
- This supersedes "Only one job at a time" under Consequences, and the per-card-queue objection
  under "Agent picks `gpu_ids`" for the owner's own web-UI jobs.

# ADR-0020: Add optional OSS creative/training tools alongside ComfyUI

- **Status:** Accepted
- **Date:** 2026-08-08
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
ComfyUI is powerful but node-graph-based and intimidating for casual users.
Family members want **simpler** image-generation UIs, and people using this repo
as a build guide should be able to pick whichever front-end suits them. Separately,
there is no on-box **training** capability (LoRA / fine-tunes) yet.

Four OSS tools were selected to add:
- **[ai-toolkit](https://github.com/ostris/ai-toolkit)** (Ostris) — diffusion-model
  **training** suite (LoRA/fine-tune) with a web UI. *This is the training tool.*
- **[Fooocus](https://github.com/lllyasviel/Fooocus)** (lllyasviel) — the simplest
  "type a prompt, get an image" UI.
- **[SwarmUI](https://github.com/mcmonkeyprojects/SwarmUI)** (mcmonkey) — a friendly
  UI that itself drives a ComfyUI backend (best of both worlds).
- **[InvokeAI](https://github.com/invoke-ai/InvokeAI)** (Invoke) — a polished
  canvas/workflow app.

Constraints that shape the install:
- **Must not interfere** with the existing native stack (llama.cpp + llama-swap
  on the V100s/P100, ComfyUI on the V100s) or the Docker app tier. → each tool gets
  its **own venv** and its **own port**; none share a process or Python env.
- **Volta/Pascal + CUDA 12.x only** (ADR-0003). Modern image tools increasingly pin
  torch wheels that **drop sm_70/sm_60 kernels**: every cu130 build, plus torch 2.7's
  cu128 build and the cu128/cu129 builds from 2.11 on. (This line first said "CUDA 13.x
  / torch ≥2.7"; corrected in the 2026-10-15 addendum below.) Each tool must be
  installed against a **cu124 / torch 2.6.0** build (the ComfyUI-proven one) — see
  the per-tool notes in [`../optional-tools.md`](../optional-tools.md).
- **Agent cannot sudo.** Builds/venvs are user-space; each tool ships a systemd unit
  under `scripts/` that the owner installs by hand.

## Decision
Install the four tools **natively** (venv per tool, following the same pattern as
ComfyUI), each on its **own port**, each **monitored by the `server-status` page**,
each with a **reproducible install script** in `scripts/` and docs in
`optional-tools.md`. They are **optional add-ons**: the core serving stack does not
depend on them, and a follower can install any subset.

Port map (each tool's own default where free; InvokeAI moved off 9090 which
collides with the llama-swap management port):

| Tool | Purpose | Port |
|------|---------|------|
| ai-toolkit UI | model **training** (LoRA/fine-tune) | 8675 |
| Fooocus | simple image gen | 7865 |
| SwarmUI | image gen (ComfyUI-backed) | 7801 |
| InvokeAI | image gen (canvas/pro) | 9091 |

**Model sharing with ComfyUI** (checkpoints/LoRAs/VAEs) is desirable to avoid
duplicating tens of GB. Approach: get each tool running standalone first, then
point it at ComfyUI's existing `models/` tree. **Done for SwarmUI** — it adds
`/srv/ai/comfyui/models` as a second `ModelRoot` (+ three folder-name aliases) in
`Data/Settings.fds`, which makes SwarmUI emit a ComfyUI `extra_model_paths` file
for its self-started backend; weights are read in place, downloads stay in
SwarmUI's own dir (`DownloadToRootID=0`). See `docs/optional-tools.md` (SwarmUI ›
Models). Remaining tools tracked as follow-ups.

We use SwarmUI's **self-starting** ComfyUI backend (isolated process/venv/nodes,
pinned v0.30.1) rather than the **"ComfyUI API By URL"** backend pointed at our
primary ComfyUI. The API route auto-discovers models but (a) requires SwarmUI's
`Swarm*` custom nodes installed in our ComfyUI or core features break, (b) couples
the two instances' lifecycle and GPU/VRAM (no start/stop/restart control over an
external URL), (c) couples node/ComfyUI versions, and (d) still needs the
`ModelRoot` mapping for SwarmUI's model browser anyway — so it is more ongoing
maintenance, not less. `Swarm-API-Backend`/API-by-URL is reserved for adding a
**second GPU/machine** (horizontal scaling), not reusing one local ComfyUI.

**Done for InvokeAI** too, by a different mechanism: InvokeAI keeps its own model
manager DB, but its **Scan Folder** import registers files **in place**
(`inplace=true` — records the path, no copy). Pointing it at
`/srv/ai/comfyui/models/checkpoints` (and `diffusion_models`) reuses the ComfyUI
weights; InvokeAI's own `models/` dir stays ~empty. Only the architectures InvokeAI
supports probe successfully — **SD 1.5 / SDXL** checkpoints and several **FLUX**
single-file checkpoints (incl. Krea); non-SD/SDXL/FLUX comfy files (Wan, Qwen-Image,
MiniMax-H3, standalone VAEs/encoders, GGUF) fail probing with "unable to determine
model type" and are skipped. Trade-off vs. SwarmUI: it's a **one-time import per
model** (re-scan when new checkpoints are added) rather than a live folder view, and
the referenced files must not be moved out of the ComfyUI tree. See
`docs/optional-tools.md` (InvokeAI › Models).

## Consequences
- Positive: non-technical users get approachable UIs; the repo becomes a
  pick-and-choose guide; on-box LoRA training becomes possible.
- Positive: isolation (own venv + port) means a broken/updated tool cannot take
  down llama-swap or ComfyUI.
- Negative / trade-offs: more venvs = more disk (mitigated by the cu124 torch being
  shared-version, and by putting cold model weights on the bulk tier); each tool
  fights the current of being built for newer GPUs, so some install pins must be
  hand-reconciled to the torch-2.6 line and the newest models may not run on Volta.
- Follow-ups / things to watch:
  - Configure shared model dirs with ComfyUI (done for SwarmUI via `ModelRoot`
    and for InvokeAI via in-place Scan Folder import; Fooocus pending).
  - `ffmpeg` is not installed system-wide — needed for ai-toolkit **video/audio**
    training (torchcodec) and possibly other tools; hand to owner as `apt install`.
  - Each tool's own auto-updater may reintroduce a cu130 torch; pin/verify on update.

## Alternatives considered
- **Docker the new tools** — rejected for the GPU tools for the same reason as
  ADR-0006 (native GPU tiers avoid container CUDA/driver friction on Volta).
- **Only add one UI** — rejected; the whole point is to compare ease-of-use and let
  users/followers choose.
- **Use each tool's bundled installer as-is** — rejected: they pull cu130/torch-2.13
  wheels with no sm_70 kernels, which cannot run on this hardware.
- **SwarmUI "ComfyUI API By URL" → our primary ComfyUI** (instead of its
  self-starting backend) — rejected: needs SwarmUI's `Swarm*` custom nodes in our
  ComfyUI or features break, couples lifecycle/GPU/version between the two
  instances, and still needs the model-path mapping for the browser. Self-start +
  shared model paths keeps them isolated while sharing weights. (Details in
  Consequences and `docs/optional-tools.md`.)

## Addendum 2026-10-15: the image-gen tools stay off at boot (audit C13)

**Owner decision.** Fooocus, SwarmUI and InvokeAI are disabled at boot and only
start when someone starts them, from the status page (Services ▶ Start / ⏹ Stop)
or with `sudo systemctl start <unit>`. The runtime already behaved this way. The
units are disabled, quiet hours only stops them, and `scripts/gpu-uvm-reset.sh`
leaves them stopped after a UVM reload. But the install scripts and
`docs/optional-tools.md` still told you to run `systemctl enable --now`, so a
fresh install would have made them start at every boot.

**Fix.** The three installers and the three snippets in `optional-tools.md` now
install the unit and run `daemon-reload` without enabling it. They then show
`sudo systemctl start` (or the status page) for a first run. The unit files keep
their `[Install] WantedBy=multi-user.target` section, like the on-demand
`comfyui-qwen`, so enabling stays possible but is never the default. Nothing
changed live: all three units were already disabled and stopped.

## Addendum 2026-10-15: the UVM reset leaves the on-demand tools stopped (audit C12)

**Problem.** `scripts/gpu-uvm-reset.sh` stopped only llama-swap and the two
ComfyUI instances. It never stopped the on-demand tools (comfyui-qwen, Fooocus,
SwarmUI, InvokeAI) or ai-toolkit-ui. It found other holders with
`nvidia-smi --query-compute-apps`, which misses processes such as an
`nvidia-smi dmon` left in a shell. Any process still holding `/dev/nvidia-uvm`
makes `rmmod nvidia_uvm` fail. Under `set -e` the script then exited before its
restart step and left llama-swap down. Its final check imported torch with the
system `python3`, which has no torch, so it never checked anything.

**Owner decision.** The reset stops every GPU service but restarts only the
always-on ones that were running (llama-swap, comfyui-open, comfyui-secure,
ai-toolkit-ui). The on-demand services stay stopped. The summary lists the ones
that were running, so they can be started again from the status page. That
matches how they boot: never on their own.

**Fix.** The script was rewritten:
- It shows a plan and asks for confirmation (`--yes` without a terminal,
  `--dry-run` works without root). After the prompt it looks again and stops
  every GPU unit, which also cancels a pending auto-restart. If a unit won't
  stop, it leaves the module alone.
- It kills the remaining `/dev/nvidia-uvm` holders (found with `fuser`; TERM,
  then KILL, never PID 1) and retries `rmmod`. After `modprobe` it checks that a
  new CUDA context sees every GPU: `llama-server --list-devices`, run as the
  binary's owner with `CUDA_DEVICE_ORDER=PCI_BUS_ID`.
- The restart also runs from an EXIT trap after a failure or interrupt, and it
  loads `nvidia_uvm` first if it's missing. While it runs, Ctrl-C, TERM and HUP
  are ignored by the script and by the `modprobe` and `systemctl start` it runs.
  A terminal Ctrl-C goes to the whole process group, so ignoring it only in the
  shell would still kill those. Ctrl-\ still kills it. A closed stdout (the SSH
  session dropped) doesn't stop it either. Each restarted unit must be active
  afterwards. comfyui-secure's storage condition makes `systemctl start` exit 0
  without starting it.
- A lock in `/run` stops two resets from running at once. The lock file is
  0600: `flock` works on a read-only descriptor, so anyone who could open it
  could block a reset. Exit status: 0 OK, 1 failed or unverified, 2 usage, not
  root or locked, 128+signal if interrupted before the restart step.

A mock harness (242 checks, 38 of 38 mutants killed) covers each step. It covers
interrupts at every step, both to the script and to its process group as a
terminal sends them, a second Ctrl-C during the restart, and stdout closing
mid-reset. That last test found one more bug: `reload_uvm` returned the status
of its last `echo`, so with stdout gone a good reload counted as a failure. It
also covers stuck, crash-looping and condition-skipped units, and the lock
file's mode. Two reviews found the process-group Ctrl-C and lock-mode problems,
both fixed. They also noted that `sudo` runs a script `brad` can edit. Every
`sudo /srv/ai/scripts/...` step in the runbook works the same way, so that is
left to a separate decision. It wasn't changed here.

## Addendum 2026-10-15: which torch wheels lack sm_70 (audit D5)

**Correction.** The Context section said the tools' installers pin "CUDA 13.x / torch
≥2.7" wheels that drop sm_70. "torch ≥2.7" was too broad. PyTorch picks each wheel's
kernels per CUDA variant *and* release (`.ci/manywheel/build_cuda.sh`, and
`build_env_setup.py` from 2.13):

- Every cu130 build starts at sm_75.
- torch 2.7's cu128 build starts at sm_75, and so do the cu128/cu129 builds from 2.11 on.
- torch 2.8–2.10 put sm_70 back into cu128/cu129 on purpose (pytorch/pytorch#157517).
  That is why `comfyui-qwen` runs torch 2.8.0+cu128 on a V100 (ADR-0024).
- cu126 has kept sm_50/60/70 in every release; its wheels exist through torch 2.14.1.

PyPI's default torch wheel has been cu130 since 2.11, so a bare `pip install -U` that
drags torch up breaks any of these venvs. InvokeAI's `cuda` extra moved from
`torch==2.7.1+cu128` (at install, 2026-08-08) to `torch==2.13.0+cu130` (v6.14.2);
neither has sm_70. The table and the check command are in
[`../optional-tools.md`](../optional-tools.md#which-torch-wheels-run-on-the-v100s-sm_70).

**The decision stands.** The tools stay on torch 2.6.0+cu124: it is proven here, and it
also covers sm_50 (the idx0 Titan X) and sm_60 (a returning P100). A tool that needs
torch ≥2.7 could use a cu126 wheel, or a 2.8–2.10 cu128 one, after a re-test. Measured
2026-10-15 with `torch._C._cuda_getArchFlags()`: the ai-toolkit, Fooocus and InvokeAI
venvs and SwarmUI's backend venv all report `sm_50 sm_60 sm_70 …`. Only the installer
comments and the docs changed.

## Addendum 2026-12-16: ai-toolkit v0.14.3, pinned and patched for torch 2.6

ai-toolkit moved from `f4e9130` (v0.12.8, 2026-08-07) to `012d09f68` (v0.14.3,
2026-12-15). That is 286 upstream commits, including fixes for path traversal in the
caption/delete routes and for missing auth on write endpoints. Torch stays at
2.6.0+cu124. The only dependency changes were `torchcodec` 0.9.1 → 0.15.0, which we
keep at 0.3.0, and `fastapi`/`uvicorn`, which were already in the venv via gradio. A
pip dry-run changed nothing.

Three changes to how we run it:
- **Patched for torch 2.6.** Upstream `custom_op` kernels return `list[torch.Tensor]`,
  which torch 2.6 rejects. Because of that, `extensions_built_in.diffusion_models`
  (all the modern image/video models) had not imported even on v0.12.8.
  `scripts/patch-ai-toolkit-torch26.py` rewrites those signatures to `typing.List`.
  After that, all 360 modules import (on v0.12.8: 127 plus the broken package).
- **Pinned and staged.** `install-ai-toolkit.sh` checks out a tested `AITK_REF` instead of
  `git pull`. It refuses to run while the service is up, and it backs up the DB first.
  Upgrades are staged in a separate clone (`AITK_REPO`), as for llama.cpp (ADR-0043).
- **Auth on.** The UI was reachable from the LAN and the tailnet with no auth, and
  `/api/settings` returns the HF token. The installer now generates `AI_TOOLKIT_AUTH`
  in `ui.env`. This also prepares for an agent-facing MCP bridge, which would
  authenticate with the same token.

Audio/video training still needs system FFmpeg: torchcodec cannot load at all without
it, and the new audio code also uses torchcodec encoders. No GPU training run was done
for this upgrade, because both V100s were serving models.


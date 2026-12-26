# Optional add-on tools (training + alternative image-gen UIs)

These are **optional** OSS tools installed alongside — not replacing — ComfyUI and
the LLM serving stack. Rationale, isolation strategy and the port map are in
[ADR-0020](adr/0020-additional-oss-creative-tools.md). If you are following this
repo as a build guide, install any subset you like; the core stack does not depend
on them.

**Common ground rules on this hardware (2× Tesla V100 = sm_70, CUDA 12.x; idx0 is the
GTX Titan X stopgap, sm_52 — ADR-0017):**
- Each tool gets its **own venv** and its **own port** — nothing shares a Python
  environment or process with llama-swap / ComfyUI.
- Each tool runs on the **cu124 / torch 2.6.0** wheel (the ComfyUI-proven build whose
  kernel list includes `sm_70`, plus `sm_50`/`sm_60`). The tools' own installers
  increasingly pin torch wheels **without `sm_70`** — those fail with *"no kernel image
  is available for execution on the device"*. Whether a wheel has `sm_70` depends on
  its **CUDA variant *and* torch version**, not simply on "torch ≥ 2.7" — see
  [which torch wheels run on the V100s](#which-torch-wheels-run-on-the-v100s-sm_70)
  below, and ADR-0003.
- Services are native systemd units under `scripts/`. The agent can't `sudo`, so
  **you install them by hand** (commands below).
- The three **image-gen** tools (Fooocus/SwarmUI/InvokeAI) each hold VRAM on a V100
  while running and can OOM the LLM/ComfyUI tiers, so they are run **on demand**:
  keep their units **disabled at boot** and start/stop them from the status
  dashboard's per-service **▶ Start / ⏹ Stop** buttons. Quiet hours stops any left
  running. See [server-setup.md](server-setup.md#on-demand-creative-tool-services-fooocus--swarmui--invokeai).

| Tool | Purpose | Port | Status |
|------|---------|------|--------|
| [ai-toolkit](#ai-toolkit-training) | model **training** (LoRA/fine-tune) | 8675 | installed |
| Fooocus | simple image gen | 7865 | installed |
| SwarmUI | image gen (ComfyUI-backed) | 7801 | installed |
| InvokeAI | image gen (canvas/pro) | 9091 | installed |

### Which torch wheels run on the V100s (sm_70)

PyTorch picks each wheel's GPU kernels per **CUDA variant and release**, so neither
"torch ≥ 2.7" nor "only CUDA 13" is the right rule. From the upstream build scripts
(`.ci/manywheel/build_cuda.sh` on `release/2.6`–`2.12`, `build_env_setup.py` on
`release/2.13`/`2.14`; x86_64 wheels, checked 2026-10-15):

| torch | cu124 / cu126 | cu128 / cu129 | cu130 and newer |
|---|---|---|---|
| 2.6 | ✅ sm_50 · 60 · 70 … | — | — |
| 2.7 | ✅ | ❌ sm_75+ only | — |
| 2.8 – 2.10 | ✅ | ✅ sm_70+ (no sm_50/60) | ❌ sm_75+ (2.9+) |
| 2.11 – 2.14 | ✅ cu126 | ❌ sm_75+ | ❌ sm_75+ |

- **cu126 (and older) is the only variant that has kept `sm_70` in every release**;
  cu126 wheels exist through torch 2.14.1.
- The **default PyPI wheel has been cu130 since torch 2.11** (2.8–2.10 were cu128; checked
  in each release's PyPI metadata), so a bare `pip install -U torch` in any of these venvs
  pulls a wheel with **no `sm_70`**. Always pass the `--index-url` of a known-good variant.
- `sm_50` covers the Titan X (sm_52); `sm_60` only matters if a P100 returns to idx0.
- Check a venv before trusting it (no GPU needed):
  `CUDA_VISIBLE_DEVICES= <venv>/bin/python -c "import torch; print(torch.__version__, torch._C._cuda_getArchFlags())"`.
  Measured 2026-10-15: `ai-toolkit`, `comfyui`, `fooocus`, `invokeai` and the SwarmUI
  backend venv are 2.6.0+cu124 (`sm_50 sm_60 sm_70 …`); `comfyui-qwen`
  (deleted 2026-12-25) was 2.8.0+cu128 (`sm_70 … sm_120`, ADR-0024).

---

## ai-toolkit (training)

**What it is.** [Ostris **AI Toolkit**](https://github.com/ostris/ai-toolkit) — an
all-in-one training suite for diffusion image/video models (LoRA and fine-tunes)
with a web UI for starting/monitoring jobs. Created and maintained by **Ostris**;
licensed **MIT**. This is our **training** tool (the other three add-ons are for
generation).

**Why these versions (the Volta caveat).** ai-toolkit's own installer (the
"AI Toolkit Manager", and its manual `requirements`) pins **torch 2.13.0 + cu130**
aimed at Blackwell/sm120. CUDA 13.x wheels dropped the `sm_70`/`sm_60` kernels, so
the stock install cannot run on our V100s. We install against **torch 2.6.0 +
cu124** instead and reconcile the torch-version-locked deps to that line:

| Upstream pin | Installed here | Why |
|---|---|---|
| `torch 2.13.0+cu130` (via manager) | `torch 2.6.0+cu124` | cu130 has no sm_70 kernels; 2.6.0+cu124 does |
| `torchcodec==0.15.0` | `torchcodec==0.3.0` | 0.3.0 is the torch-2.6 release |
| `torchao==0.10.0` | `torchao==0.9.0` | 0.9.0 matches the torch-2.6 line |
| `transformers 5.5.3`, `diffusers`@git | kept | import & run fine on torch 2.6 |

A constraints file hard-pins the torch trio during `pip install` so no transitive
dep silently pulls a newer (sm_70-less) torch back in.

**Source patch for torch 2.6.** Upstream's `torch.library.custom_op` kernels annotate
returns as `-> list[torch.Tensor]`, which torch 2.6 rejects at import ("infer_schema:
Return has unsupported type"). One of them is in `toolkit/util/convrot_quant.py`, so the
whole `extensions_built_in.diffusion_models` package (Qwen-Image, FLUX.2, Wan, …) failed
to import, even on the v0.12.8 install. The installer runs
[`scripts/patch-ai-toolkit-torch26.py`](../scripts/patch-ai-toolkit-torch26.py), which
rewrites only those signatures to `typing.List[...]` (5 lines at v0.14.3). After that,
all 360 `toolkit`/`jobs`/`extensions_built_in` modules import.

**Version.** The installer checks out `AITK_REF`, a commit staged here first
(currently `012d09f68`, v0.14.3; previous `f4e9130`, v0.12.8). Upstream moves fast, so
don't `git pull` the live tree. Upgrade like llama.cpp:

1. Stage it in a separate clone. Point the clone's venv at ours, give it a copy of the
   DB made with `sqlite3 aitk_db.db ".backup …"` (not `cp`, because the data is in the
   WAL), and run the installer against it:
   `AITK_REF=<commit> AITK_REPO=/srv/ai/src/ai-toolkit-next scripts/install-ai-toolkit.sh`
2. Smoke-test it on another port: `node dist/cron/fileServer.js start --port 8676`.
3. Bump `AITK_REF` in the script.
4. Upgrade the live tree:

```bash
sudo systemctl stop ai-toolkit-ui && /srv/ai/scripts/install-ai-toolkit.sh \
  && sudo systemctl start ai-toolkit-ui
```

The installer refuses to run while the service is up, because the build rewrites
`ui/.next` under it. It backs the DB up to `aitk_db.db.bak-<commit>-<time>` (mode 600).
To roll back, run the same command with `AITK_REF=f4e9130`.

**Install (reproducible).** Everything above is codified in
[`scripts/install-ai-toolkit.sh`](../scripts/install-ai-toolkit.sh):

```bash
/srv/ai/scripts/install-ai-toolkit.sh
```

It clones to `/srv/ai/ai-toolkit`, creates `/srv/ai/venvs/ai-toolkit`
(`--without-pip` + get-pip.py, because `python3-venv` isn't installed system-wide —
same trick as the ComfyUI venv), installs the reconciled deps, symlinks
`ai-toolkit/venv → venvs/ai-toolkit` (the UI worker looks for `TOOLKIT_ROOT/venv/
bin/python`), and builds the Next.js UI (prisma SQLite DB at
`/srv/ai/ai-toolkit/aitk_db.db`).

**Run it (port 8675).**

```bash
# one-off, foreground
cd /srv/ai/ai-toolkit/ui && npm run start
```

As a service (needs sudo — hand-installed like the ComfyUI units):

```bash
sudo cp /srv/ai/scripts/ai-toolkit-ui.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ai-toolkit-ui
# logs: journalctl -u ai-toolkit-ui -f
```

The UI is then at `http://<server>:8675`. It appears on the
[status page](server-setup.md) Services panel ("AI Toolkit").

**Training GPU (ADR-0052).** The UI stays on and uses no GPU while idle. Each training job
runs on **one V100, chosen on the status page** (the AI Toolkit row's idx1/idx2 selector;
default idx2). The `gpu_ids` set in the UI is ignored. When a job starts it leases that card
through [`scripts/gpu_lease.py`](../scripts/gpu_lease.py), using the `sitecustomize` hook that
`ai-toolkit-ui.service` puts on `PYTHONPATH`:

- the LLM on that card is unloaded (idx1 = `coding`, idx2 = `chat`) and reloaded when the job ends;
- ComfyUI is asked to let go of the card;
- llama-swap and ComfyUI refuse to load onto the card until the job ends.

If the card can't be freed (for example, a render is running), the job exits 75 straight away.
Check the cards with `python3 scripts/gpu_lease.py status`. A lease left behind by a
dead job is cleared by the status service within 60 s, or at once with `gpu_lease.py sweep`.

**MCP bridge (agents drive training).** `ai-toolkit-mcp.service` (`:9002`, mcpo entry
`ai-toolkit`, admin-only in Open WebUI) runs our fork of griptape's
[ai-toolkit MCP server](https://github.com/bradrlaw/griptape-nodes-library-ai-toolkit-mcp/tree/aiserver).
The unit sets these knobs:

- datasets come only from `ai-toolkit/datasets` and `/srv/ai/datasets`;
- all jobs go on one queue;
- `ai_toolkit_status` includes this machine's `site_status`;
- `training_guide('site')` serves [`config/ai-toolkit-mcp/site-notes.md`](../config/ai-toolkit-mcp/site-notes.md).

Like the secure ComfyUI bridge, only localhost and mcpo can reach it (ADR-0026).

```bash
/srv/ai/scripts/setup-ai-toolkit-mcp.sh                 # as brad: fork at AITK_MCP_REF -> venvs/ai-toolkit-mcp
sudo /srv/ai/scripts/install-ai-toolkit-mcp-service.sh  # unit
sudo /srv/ai/scripts/setup-firewall.sh                  # container -> host :9002
/srv/ai/scripts/verify-mcp-lockdown.sh --section aitk
```

To update the bridge, rebase the fork's `aiserver` branch on upstream, push it, bump
`AITK_MCP_REF`, and re-run the setup script. The setup script also runs the fork's tests.

**Auth (on by default since 2026-12-16).** `:8675` is reachable from the LAN and the
tailnet, and without auth anyone there can read the HF token from `GET /api/settings`.
When `AI_TOOLKIT_AUTH` is set, the UI asks for the token once per browser and 401s the
`/api/*` routes without it. Since v0.14 it also protects image and file reads with a
rolling read key. The installer creates `/srv/ai/ai-toolkit/ui.env` (mode 600) with a
random token if none is set. Read the token there. Clients send it as
`Authorization: Bearer <token>`.

```ini
AI_TOOLKIT_AUTH=<generated>
HF_TOKEN=hf_xxx   # optional, for gated models like FLUX.1-dev (or set it in the UI)
```

**GPU / device.** The service sets `CUDA_DEVICE_ORDER=PCI_BUS_ID`, so a job's
`device: cuda:1` / `cuda:2` maps to the V100s as numbered by `nvidia-smi`
(idx0=GTX Titan X stopgap, was the P100; idx1/2=V100). Training is heavy — run it
when the target V100 isn't busy serving an LLM (e.g. switch llama-swap to a mode that
frees idx2, or stop the relevant model). The 32 GB V100s can do FLUX.1 / SDXL LoRA;
the 12 GB Titan X on idx0 is too small for most modern training (and busy serving
`small`).

**Limitations on Volta.**
- **Video/audio training** (Wan, MiniMax-H3, Ace-Step) needs system FFmpeg for
  `torchcodec`: `sudo apt install ffmpeg`. Image LoRA training does **not** — the
  torchcodec import is lazy (only when a video/audio dataset loads).
- No fp8 / FlashAttention-2 on sm_70; the newest models (e.g. FLUX.2) that assume
  those may not train. Stick to FLUX.1 / SDXL / SD1.5 / Qwen-Image for reliable runs.

**Attribution.** Ostris AI Toolkit © Ostris, MIT License —
<https://github.com/ostris/ai-toolkit>. Consider supporting the project via
[Ostris Cloud](https://cloud.ostris.com).

---

## Fooocus (image gen)

**What it is.** [**Fooocus**](https://github.com/lllyasviel/Fooocus) by
**lllyasviel** (Lvmin Zhang, author of ControlNet/Forge) — a deliberately
minimal, "just type a prompt" SDXL image generator. No node graph, few knobs:
the opposite of ComfyUI, aimed at family members who want good SDXL images with
zero setup. Under the hood it's a vendored 2024 ComfyUI fork (`ldm_patched`).
Licensed **GPL-3.0**.

**Why these versions (the Volta + web-stack caveats).** Two stock-install traps on
this box, both fixed by the installer:

| Upstream default | Installed here | Why |
|---|---|---|
| `torch==2.1.0` (launch.py) | `torch 2.6.0+cu124` | 2.1.0 has no cp312 wheels (we're on Py 3.12); cu124/2.6.0 keeps sm_70/sm_60 |
| `torchvision` (implicit) | `torchvision==0.21.0` | matches the torch-2.6 line |
| `fastapi`/`starlette` *(unpinned)* | `fastapi==0.103.2`, `starlette==0.27.0`, `anyio==3.7.1` | a 2026 index resolves these to starlette ≥1.x, which breaks gradio 3.41.2 with *"Jinja2Templates unhashable type: dict"* at UI launch |
| `pydantic` *(unpinned)* | `pydantic==2.4.2`, `pydantic-core==2.10.1` | pydantic ≥2.5 breaks fastapi 0.103 with *"FieldInfo has no attribute in_"* |

Fooocus ships `gradio==3.41.2` (2023) but leaves the FastAPI web stack unpinned;
on a 2026 package index pip pulls the latest, which is incompatible. The pins above
are the era-correct 2023 combo that matches gradio 3.41.2. They live in
`/srv/ai/Fooocus/constraints_v100.txt`.

**Install (reproducible).** Codified in
[`scripts/install-fooocus.sh`](../scripts/install-fooocus.sh):

```bash
/srv/ai/scripts/install-fooocus.sh
```

It clones to `/srv/ai/Fooocus`, creates `/srv/ai/venvs/fooocus`
(`--without-pip` + get-pip.py), installs the cu124 torch and the constrained
requirements, and verifies the `ldm_patched` backend imports on torch 2.6.

**Run it (port 7865).**

```bash
# one-off, foreground
cd /srv/ai/Fooocus && CUDA_DEVICE_ORDER=PCI_BUS_ID \
  /srv/ai/venvs/fooocus/bin/python launch.py --port 7865 --listen 0.0.0.0
```

> **Port gotcha:** `ldm_patched`'s default port is **8188 — the same as ComfyUI**.
> Always pass `--port 7865` (the service and one-liner above do). Omitting it
> collides with the running ComfyUI.

As a service (needs sudo). It runs **on demand**, so don't enable it at boot:

```bash
sudo cp /srv/ai/scripts/fooocus.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start fooocus      # or the status page's ▶ Start; ⏹ Stop when done
# logs: journalctl -u fooocus -f
```

The UI is then at `http://<server>:7865` and appears on the
[status page](server-setup.md) Services panel ("Fooocus").

> **First start is slow — this is expected.** On its **very first** launch (with
> an empty `models/checkpoints/`), `launch.py` downloads the default SDXL
> checkpoint (JuggernautXL, **~7 GB**) plus a few small LoRAs/VAEs **before it
> binds port 7865**. Until that finishes the port is closed, so the **status page
> will show Fooocus as *down*** and `journalctl -u fooocus -f` shows a
> `Downloading:` line. On a slow link this can take several minutes (or longer);
> just wait for the download to complete — the UI comes up and the status flips
> to *up* automatically. Subsequent starts are fast (model already cached). To
> skip the download entirely (e.g. a headless smoke test), add
> `--disable-preset-download` to the launch args.

**Models.** On the first real generation Fooocus downloads its default SDXL
checkpoint (JuggernautXL, ~7 GB) into `Fooocus/models/checkpoints/`, plus a few
small LoRAs/VAEs. Pass `--disable-preset-download` to skip that (e.g. a headless
smoke test). Sharing checkpoints/LoRAs with ComfyUI is a **later** step (see
ADR-0020) — for now Fooocus keeps its own model dirs.

**GPU / device.** The service sets `CUDA_DEVICE_ORDER=PCI_BUS_ID` **and pins
Fooocus to GPU 1 (a Tesla V100-32GB) via `CUDA_VISIBLE_DEVICES=1`** — left to its
own devices Fooocus grabs whichever card it deems "fastest" and had been landing on
the slow 12 GB Titan X (idx0). To use the other V100 instead, change that to `2`.
Note GPU 1 is also the `coding` LLM's card in daily mode; SDXL loads ~7 GB, so
isolate them on separate V100s if you run heavy image gen and LLM inference at
once. sm_70 has no fp8/FlashAttention-2, so Fooocus uses PyTorch cross-attention
(sdpa) here — the correct path for Volta.

**Attribution.** Fooocus © lllyasviel (Lvmin Zhang) and contributors, GPL-3.0 —
<https://github.com/lllyasviel/Fooocus>.

---

## SwarmUI (image gen — ComfyUI-backed, multi-user)

**What it is.** [**SwarmUI**](https://github.com/mcmonkeyprojects/SwarmUI) by
**Alex "mcmonkey" Goodwin** (of Stability AI's Swarm lineage) — a modular C#/.NET
web server that drives a Python **ComfyUI backend** under the hood. It gives a
friendly tabbed "Generate" UI (SDXL/Flux/etc.) on top of Comfy's power, a
raw-workflow Comfy tab for power users, and — the reason we picked it for the
family — **real multi-user accounts with per-user permissions and separate image
history**. Licensed **MIT**.

**Architecture note.** Unlike the other tools this is *not* a Python app in its
own venv — it's a .NET server that spawns a self-managed ComfyUI child. So the
"venv" here belongs to that backend at `/srv/ai/SwarmUI/dlbackend/ComfyUI/venv`,
and the .NET 10 SDK installs **user-local** to `~/.dotnet` (no sudo, no
system-wide runtime).

**Why these versions (the Volta caveats).** Two stock-install traps on this
V100 box, both handled by the installer **without editing any SwarmUI file**
(so a future `git pull` of SwarmUI stays clean — see their `AGENTS.md`):

| Upstream default | Installed here | Why |
|---|---|---|
| backend `torch` from **cu130** index (`comfy-install-linux.sh`) | pre-staged `torch 2.6.0+cu124` in the backend venv | cu130 drops sm_70/sm_60 → "no kernel image". Comfy's installer installs torch **without `-U`**, so if the trio is already present it reports "already satisfied" and skips the cu130 pull |
| backend ComfyUI @ **master** (`comfy-kitchen ≥0.2.28`) | pinned to **v0.30.1** (`comfy-kitchen 0.2.26`) | 0.2.28's `na3d` custom op uses `list[int]` typing that torch 2.6's `infer_schema` rejects (needs torch ≥2.7). v0.30.1 imports clean on torch 2.6 — same tag our native ComfyUI runs, so the backend stays on the shared cu124 build. (A newer backend would need an sm_70 torch ≥2.7 such as 2.8+cu128 — what `comfyui-qwen` runs, ADR-0024 — not the cu130 wheel its installer picks; see the [wheel table](#which-torch-wheels-run-on-the-v100s-sm_70).) |

> **Pre-stage all three wheels.** The cu130-skip only works if `torch`,
> `torchvision` **and** `torchaudio` are all already present — a partial pre-stage
> lets pip pull a cu130 `torchaudio` and you get an ABI mismatch. The installer
> stages the full cu124 trio. SwarmUI's backend `AutoUpdate` defaults `false` and
> we sit on a detached tag, so it won't drift back to master.

**Install (reproducible).** Codified in
[`scripts/install-swarmui.sh`](../scripts/install-swarmui.sh):

```bash
/srv/ai/scripts/install-swarmui.sh
```

It clones to `/srv/ai/SwarmUI`, installs user-local .NET 10, builds SwarmUI
(Release), pre-stages `dlbackend/ComfyUI` @ `v0.30.1` with the cu124 torch trio +
its requirements, and verifies the backend boots on a V100.

**Run it (port 7801).** As a service (needs sudo). It runs **on demand**, so don't
enable it at boot:

```bash
sudo cp /srv/ai/scripts/swarmui.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart server-status   # pick up the new status-page entry
sudo systemctl start swarmui           # or the status page's ▶ Start; ⏹ Stop when done
# logs: journalctl -u swarmui -f
```

The UI is then at `http://<server>:7801` and appears on the
[status page](server-setup.md) Services panel ("SwarmUI").

> **Install wizard "Python Warning" (`pip is missing`).** SwarmUI's first-run
> wizard checks the **system** `python3 -m pip` and warns if it's absent. On this
> box the system Python 3.12 is deliberately pip-less (we build venvs with
> `--without-pip`), so the wizard shows *"You have Python installed, but 'pip' is
> missing"*. The backend install itself doesn't need system pip — it runs inside
> the pre-staged `dlbackend/ComfyUI/venv` (which has its own pip) — but clear the
> warning the way it suggests: `sudo apt install python3-pip`. This is isolated and
> won't touch any existing venv or the pre-staged cu124 backend. Then reload the
> install page and proceed (Backend = ComfyUI self-starting, Models = None).

> **First launch = one-time web install wizard.** SwarmUI opens an install page on
> first run. Because the installer has already **pre-warmed the ComfyUI backend**
> (cu124/v0.30.1), the wizard's backend step is fast and Volta-safe. Pick
> **Backend = ComfyUI (self-starting)** and **Models = None** (we share existing
> weights, not the wizard's downloads); theme / network / multi-user + auth are
> genuine product choices left to you. SwarmUI restarts itself (exit code 42,
> which `Restart=always` handles) to apply the config.

**Models — shared with ComfyUI (no duplicate downloads).** SwarmUI reads our
existing ComfyUI weights directly, so nothing is re-downloaded. It auto-generates
a ComfyUI `extra_model_paths` file (`Data/comfy-auto-model.yaml`) for its managed
backend from its own **Paths** settings — one `base_path` block per `ModelRoot`,
mapping each SwarmUI folder onto ComfyUI's category names. We add
`/srv/ai/comfyui/models` as a **second `ModelRoot`** and extend three folder
settings so the ComfyUI-style names resolve (the rest already match). Set in
`/srv/ai/SwarmUI/Data/Settings.fds` under `Paths:`:

| Setting | Value | Note |
|---|---|---|
| `ModelRoot` | `Models;/srv/ai/comfyui/models` | 2nd root = the ComfyUI models tree |
| `SDModelFolder` | `Stable-Diffusion;checkpoints` | ComfyUI uses `checkpoints/` |
| `SDLoraFolder` | `Lora;loras` | ComfyUI uses `loras/` |
| `SDVAEFolder` | `VAE;vae` | ComfyUI uses `vae/` |

The other categories need no change — SwarmUI's defaults already include
ComfyUI-compatible names: `embeddings`, `controlnet`, `text_encoders;clip`,
`clip_vision`, and `unet` / `diffusion_models` (Flux, big models) /
`upscale_models` / `style_models` are forwarded verbatim. Edit `Settings.fds`
**while the service is loaded is fine** — SwarmUI re-saves settings on *startup*
(not shutdown), so a plain `sudo systemctl restart swarmui` reads the edits and
re-emits `comfy-auto-model.yaml` (a second `base_path` block appears). Verified:
generations with `flux1-dev-fp8` (checkpoints) and `krea2_turbo_bf16` (26 GB, from
`diffusion_models/`) both served straight from `/srv/ai/comfyui/models` — SwarmUI's
own `Models/Stable-Diffusion/` stays empty.

New SwarmUI downloads are **non-destructive** to ComfyUI: `DownloadToRootID=0`
means anything SwarmUI fetches lands in its *own* `Models/` (root 0), never in the
ComfyUI tree. (Heads-up: a model definition may still pull a companion file it
can't find — e.g. it grabbed a bf16 `qwen3vl_4b` text encoder even though ComfyUI
has the `fp8_scaled` variant — but that goes into SwarmUI's dir, not ComfyUI's.)

> **Why we use the self-starting backend, not "ComfyUI API By URL" → our main
> ComfyUI.** SwarmUI can instead point at an already-running ComfyUI over its API,
> which auto-discovers models from that instance's `object_info` (no path mapping
> needed). We deliberately **don't** do that:
> - **It needs SwarmUI's custom nodes inside *your* ComfyUI.** Every SwarmUI
>   workflow is built from `Swarm*` nodes (`SwarmKSampler`, `SwarmSaveImageWS` for
>   websocket image return, `SwarmLoadImageB64` for img2img/inpaint upload,
>   `SwarmEmbedLoaderListProvider`, plus DLNodes: IPAdapter, controlnet_aux, VFI,
>   segment-anything, GGUF…). Without them the backend logs *"missing the Swarm
>   core nodes! Core functionalities will be missing."* SwarmUI's own docs warn:
>   *"if you use ComfyUI API By URL … properly load in the Swarm custom node set
>   and all."* Self-start installs & version-matches these automatically.
> - **Lifecycle coupling + GPU contention.** Over API, SwarmUI can't
>   start/stop/restart or free-VRAM-manage the instance — it just talks to a URL.
>   Family image-gen would queue behind (and fight for VRAM with) our interactive
>   ComfyUI and the LLM on that card. Self-start runs an **isolated** ComfyUI
>   process SwarmUI fully controls.
> - **Version coupling.** Swarm's nodes must match SwarmUI's version; a ComfyUI
>   update on our side could break them. Self-start keeps its own pinned v0.30.1 +
>   matched nodes.
> - **You don't even escape mapping.** SwarmUI's Models tab (thumbnails, metadata,
>   ratings, downloads) is driven by scanning `ModelRoot`, so you'd still want the
>   mapping above for a good browser — `object_info` only feeds the backend's
>   usable list, not the catalog UI.
>
> Net: self-start + the 4-line path mapping gives shared weights (no duplicate
> downloads) **and** isolation. "ComfyUI API By URL" / `Swarm-API-Backend` is meant
> for adding a **second GPU/machine** (horizontal scaling), not reusing one local
> ComfyUI.

**GPU / device.** The service sets `CUDA_DEVICE_ORDER=PCI_BUS_ID`. At install
SwarmUI picks the **highest-VRAM card** (a V100-32GB) for the backend and passes
its ComfyUI child `--cuda-device <N>`; PCI_BUS_ID order makes that N map to the
same physical card in torch (idx0=Titan X, idx1/2=V100). sm_70 has no
fp8/FlashAttention-2, so the backend uses PyTorch cross-attention (sdpa) — the
correct path for Volta.

**Attribution.** SwarmUI © Alex "mcmonkey" Goodwin and contributors, MIT License —
<https://github.com/mcmonkeyprojects/SwarmUI>. Contributions to SwarmUI itself are
governed by its own `AGENTS.md`; we only *deploy* it and keep its tree pristine,
putting all customization in this repo's scripts.

---

## InvokeAI (image gen — canvas/pro studio)

**What it is.** [**InvokeAI**](https://github.com/invoke-ai/InvokeAI) by **Invoke,
Inc.** and contributors — a polished, "professional" image-generation studio: a
unified canvas with layers/inpainting/outpainting, a node **workflow** editor, and
a first-class **model manager** with its own model database. More approachable than
ComfyUI's raw graph, more capable than Fooocus. Licensed **Apache-2.0** (the most
permissive of the four tools here).

**Why this version (the Volta caveats).** Two stock-install traps on this box, both
handled by the installer:

| Upstream default | Installed here | Why |
|---|---|---|
| InvokeAI **main** requires `torch>=2.7`; its `cuda` extra pinned `torch==2.7.1+cu128` at install time (2026-08-08) and pins `torch==2.13.0+cu130` as of v6.14.2 (checked 2026-10-15) | InvokeAI **v5.11.0** + `torch 2.6.0+cu124` | neither pinned wheel has sm_70 (torch 2.7's cu128 build and every cu130 build start at sm_75) → "no kernel image" on the V100s. v5.11.0 is the newest release targeting `torch~=2.6.0`, whose cu124 wheel keeps sm_70 |
| `transformers`/`pydantic`/`fastapi`/… loosely pinned | pinned via a constraints file from v5.11.0's own `uv.lock` | a 2026 index resolves them to future majors (transformers 5.x, numpy 2.x) that break InvokeAI 5.11.0 |

The constraints file ([`scripts/invokeai-constraints.txt`](../scripts/invokeai-constraints.txt),
216 pins) is generated from InvokeAI's **v5.11.0 `uv.lock`** — the exact set they
tested (transformers 4.50.3, diffusers 0.33.0, numpy 1.26.4, pydantic 2.11.1,
fastapi 0.115.12, …). The one lock pin unavailable on PyPI, `pypatchmatch==1.0.1`
(yanked), is bumped to `1.0.2`. Because torch 2.6.0+cu124 is pre-installed and
satisfies `torch~=2.6.0`, pip leaves it untouched (no cu-agnostic re-fetch).

> **Do NOT `pip install -U invokeai`.** An upgrade past v5.11.0 needs torch ≥2.7, and
> the wheels it would pull — the `cuda` extra's `2.13.0+cu130`, or PyPI's default (cu130
> since torch 2.11) — have no sm_70 kernels, so generation breaks on the V100s. Pin
> stays at v5.11.0; moving past it means pairing a newer InvokeAI with an sm_70-capable
> torch (see the [wheel table](#which-torch-wheels-run-on-the-v100s-sm_70)) and
> re-testing, not a plain upgrade.

**Install (reproducible).** Codified in
[`scripts/install-invokeai.sh`](../scripts/install-invokeai.sh):

```bash
/srv/ai/scripts/install-invokeai.sh
```

It creates `/srv/ai/venvs/invokeai`, installs the cu124 torch, installs
`invokeai==5.11.0` against the lock constraints, writes the runtime root
`/srv/ai/invokeai` + `invokeai.yaml` (host `0.0.0.0`, port `9091`, `attention_type:
torch-sdp`), and verifies `invokeai-web` answers on `:9091`.

**Run it (port 9091).** As a service (needs sudo). It runs **on demand**, so don't
enable it at boot:

```bash
sudo cp /srv/ai/scripts/invokeai.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart server-status   # pick up the new status-page entry
sudo systemctl start invokeai          # or the status page's ▶ Start; ⏹ Stop when done
# logs: journalctl -u invokeai -f
```

The UI is then at `http://<server>:9091` and appears on the
[status page](server-setup.md) Services panel ("InvokeAI"). Port **9091** is used
(not 9090) to avoid the llama-swap management endpoint.

**Config.** Host/port and attention live in `/srv/ai/invokeai/invokeai.yaml`
(`schema_version: 4.0.2`). `attention_type: torch-sdp` forces PyTorch
scaled-dot-product attention — sm_70 has no fp8/FlashAttention, so sdpa is the
correct/only Volta path. `device: auto` resolves to the single V100 the service
makes visible.

**Models — shared with ComfyUI (in-place, no duplicate downloads).** InvokeAI has
its **own model manager and SQLite database** under `/srv/ai/invokeai/`, but it can
**register existing files in place** instead of copying them — so we reuse the
ComfyUI weights in `/srv/ai/comfyui/models` without duplicating tens of GB.

Use the model manager's **Scan Folder** workflow:

1. UI → **Model Manager** → **Scan Folder** tab.
2. Point it at `/srv/ai/comfyui/models/checkpoints` (and optionally
   `/srv/ai/comfyui/models/diffusion_models`).
3. Leave **"install in place"** enabled (the default) — this records the file's
   current path rather than copying it into InvokeAI's store.
4. Install the models it recognises (individually or all).

Registered models point straight at the ComfyUI path (e.g.
`/srv/ai/comfyui/models/checkpoints/sd_xl_base_1.0.safetensors`) and
`/srv/ai/invokeai/models/` stays ~empty (a few MB of thumbnails). Because it's
in-place, **don't move/delete those files from the ComfyUI tree** or InvokeAI loses
them.

**What imports vs. what doesn't.** Scan Folder lists *every* file it finds as
"installable", but the actual install probes each one and **only keeps the types
InvokeAI understands**; the rest fail with **"unable to determine model type"** and
are skipped automatically (harmless — it proceeds with the recognised ones):

| Recognised (installs in-place) | Skipped ("unable to determine model type") |
|---|---|
| **SD 1.5** + **SDXL** all-in-one checkpoints (DreamShaper, Juggernaut XL, Pony V6/Realism, RealVisXL, SDXL base/refiner) | Wan 2.x, Qwen-Image / Qwen-Image-Edit, MiniMax-H3 diffusion files |
| **FLUX**-based single-file checkpoints InvokeAI's FLUX probe accepts (e.g. **flux1-dev-fp8**, **Krea** variants) | Standalone VAEs, text-encoders/CLIP/T5, and GGUF-quantised transformers |

InvokeAI's FLUX support is stronger than expected — it picks up several of the
comfy single-file FLUX/Krea transformers in `diffusion_models/`. Non-SD/SDXL/FLUX
architectures (Wan video, Qwen image, MiniMax) aren't InvokeAI model types, so
expect them to be skipped. See [ADR-0020](adr/0020-additional-oss-creative-tools.md).

**Single-file loaders still fetch a little config from the Hub (this is normal).**
A `.safetensors` checkpoint holds only tensor **weights** — not the diffusers
pipeline layout (`model_index.json`, per-submodel `config.json`) or the **tokenizer**
vocab/merges. So the first time you generate with an imported single-file model,
diffusers' single-file loader downloads those **small config/tokenizer files** from
the canonical HF repo (e.g. `stabilityai/stable-diffusion-xl-base-1.0`) and then
reads the **actual weights from the local ComfyUI file** — the multi-GB weights are
*not* re-downloaded. It caches under `~/.cache/huggingface` (user `brad`) and is
reused thereafter, so it needs outbound network **once per architecture** (SD1.5 /
SDXL / FLUX each have their own tiny config repo), then works offline.

Two consequences on this box:

- The service sets `HF_HUB_ENABLE_HF_TRANSFER=1`, which **requires** the
  `hf_transfer` package or the fetch aborts with *"'hf_transfer' package is not
  available"*. It's installed in the venv (and pinned in `install-invokeai.sh`).
- For **FLUX/Krea** single-file checkpoints the fetch is **larger** — the comfy file
  is only the transformer, so diffusers pulls the FLUX text-encoder/VAE config stack
  (T5 can be sizeable). We already have `t5xxl`, `clip_l`, and `ae.safetensors` in
  `comfyui/models`, but InvokeAI won't auto-associate them with an imported
  single-file FLUX model — the model-sharing limitation noted above.

**GPU / device.** The service sets `CUDA_DEVICE_ORDER=PCI_BUS_ID` and pins InvokeAI
to **GPU 1 (a Tesla V100-32GB)** via `CUDA_VISIBLE_DEVICES=1` (idx0 is the slow
12 GB Titan X). Verified it loads onto `Tesla V100-PCIE-32GB`. Change to `2` to use
the other V100.

**Attribution.** InvokeAI © Invoke, Inc. and contributors, Apache-2.0 —
<https://github.com/invoke-ai/InvokeAI>.

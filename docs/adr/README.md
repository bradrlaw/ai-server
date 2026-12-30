# Architecture Decision Records (ADRs)

This directory tracks significant decisions for the headless AI server project,
using the [ADR](https://adr.github.io/) pattern (lightweight Nygard style).

## Why
Capture the *context* and *rationale* behind decisions so future work (and future
sessions) don't re-litigate settled choices or lose the reasoning behind them.

## Conventions
- One decision per file: `NNNN-short-title.md` (zero-padded, incrementing).
- Never delete an ADR. To reverse a decision, add a **new** ADR and set the old
  one's status to `Superseded by ADR-XXXX`.
- Statuses: `Proposed` -> `Accepted` -> (`Deprecated` | `Superseded`).
- Keep them short. Link to `../server-setup.md` for deep technical detail.

## Index
| ADR | Title | Status |
|-----|-------|--------|
| [0001](0001-keep-all-work-under-srv-ai.md) | Keep all work under `/srv/ai` | Accepted |
| [0002](0002-preserve-580-driver-decouple-toolkit.md) | Preserve nvidia-580-server driver; decouple CUDA toolkit | Accepted |
| [0003](0003-use-cuda-12.9-not-13.md) | Use CUDA 12.9 (not 13.x) for Pascal/Volta support | Accepted |
| [0004](0004-llama-cpp-primary-vllm-secondary.md) | llama.cpp as primary engine, vLLM secondary | Accepted (vLLM track abandoned 2026-07-18) |
| [0005](0005-gpu-workload-split.md) | GPU workload split (P100 aux, V100 primary) | Accepted |
| [0006](0006-containerize-inference-stack.md) | Containerize the inference stack | Accepted (hybrid) |
| [0007](0007-litellm-openai-api-gateway.md) | LiteLLM as OpenAI-style API gateway/router | Accepted |
| [0008](0008-primary-coding-model-qwen3.6-27b.md) | Primary coding model = Qwen3.6-27B dense (35B-A3B MoE alt) | Superseded by 0029 (coding); MoE `chat` stands |
| [0009](0009-gpu-shroud-fan-control.md) | GPU shroud fan control via nct6775 PWM + nvidia-smi temps | Accepted |
| [0010](0010-overall-serving-architecture.md) | Overall serving architecture (gateway + on-demand router + aux) | Accepted |
| [0011](0011-mcp-hosting-inventory.md) | MCP server hosting & inventory (mcpo) | Accepted |
| [0012](0012-comfyui-image-generation-mcp.md) | ComfyUI image-generation MCP tool (vendored comfyui-mcp-server) | Accepted |
| [0013](0013-dual-comfyui-instances.md) | Dual ComfyUI instances (open + password-locked), one per V100 | Accepted |
| [0014](0014-p100-fast-fp16-carveout.md) | Patch llama.cpp to disable FAST_FP16 on the Tesla P100 (sm_60) | Accepted |
| [0015](0015-llama-swap-serving-modes.md) | llama-swap serving modes (base + overlay) | Accepted |
| [0016](0016-personal-assistant-gateways.md) | Personal-assistant gateway layer (OpenClaw + Hermes) | Accepted |
| [0017](0017-p100-hbm-ecc-death-titan-x-stopgap.md) | P100 HBM2 ECC death: diagnosis + Titan X stopgap swap | Accepted |
| [0018](0018-gpu-upgrade-eval-16-32gb.md) | GPU upgrade eval (16/24/32 GB): arch→CUDA→feature→bandwidth→fit | Accepted |
| [0019](0019-ups-graceful-shutdown-nut.md) | UPS graceful shutdown via NUT | Accepted |
| [0020](0020-additional-oss-creative-tools.md) | Add optional OSS creative/training tools alongside ComfyUI | Accepted |
| [0021](0021-v100-field-guide-eval-dflash2-ecc.md) | V100 field-guide eval: DFlash2 & ECC-off deferred (no action) | Accepted |
| [0022](0022-samba-share-srv-ai.md) | Share /srv/ai over SMB (Samba) on Tailscale + LAN | Accepted |
| [0023](0023-filebrowser-nonroot.md) | Run the Filebrowser container as non-root (1000:1000) | Accepted |
| [0024](0024-qwen-image-2.1-comfyui-instance.md) | On-demand Qwen-Image 2.1 ComfyUI instance (comfyui-qwen, :8190); retired 2026-12-16, Qwen-Image 2.1 runs on the main 0.48 tree | Superseded |
| [0025](0025-aichat-terminal-client-mcp.md) | aichat terminal client with comfyui-secure MCP tools | Accepted |
| [0026](0026-secure-mcp-bridge-network-lockdown.md) | Lock the secure ComfyUI MCP bridges to localhost + mcpo | Accepted |
| [0027](0027-status-dashboard-login-csrf.md) | Sign-in + CSRF protection for the status dashboard (:9095) | Accepted |
| [0028](0028-host-firewall-ufw.md) | Host firewall (ufw) with a container→host allowlist | Accepted |
| [0029](0029-qwen3.8-27b-migration.md) | Migrate `coding` + `big` to Qwen3.8-27B (`reasoning_effort=medium`) | Accepted |
| [0030](0030-llama-cpp-b11819-update.md) | Update llama.cpp from b9850 to b11819 (+17% `coding` decode, no flag changes) | Superseded by 0043 |
| [0031](0031-vision-projectors-on-chat-slots.md) | Vision (mmproj) on `coding`, `big`, `chat` (CPU) and `small` | Accepted |
| [0032](0032-qwen3.8-flash-next-strata-evaluation.md) | Qwen3.8-Flash-Next on the Strata engine: evaluation result (Q4_K_XL candidate, not yet in production) | Accepted |
| [0033](0033-flash-next-strata-in-llama-swap.md) | Flash-Next (Strata) as a swappable `flash` model in llama-swap + LiteLLM | Accepted |
| [0034](0034-browser-fetch-mcp.md) | Headless-browser fetch MCP (`browser-fetch`) for Reddit and other fetch-hostile sites | Accepted |
| [0035](0035-kernel-crash-hardening.md) | Kernel crash hardening: MGLRU off, panic-on-oops reboot | Accepted |
| [0036](0036-v100-pcie-x16-and-tensor-split.md) | V100 PCIe x16 and `-sm tensor` for `big`: measurements | Accepted |
| [0037](0037-fan-failure-protection-and-alerts.md) | Fan-failure protection (power cap, thermal shutdown) and ntfy alerts | Accepted |
| [0038](0038-nvme-boot-disk-clone.md) | Bootable WD Green clone of the Intel boot NVMe, weekly rsync | Proposed |
| [0039](0039-github-actions-self-hosted-runner.md) | Ephemeral containerised GitHub Actions runner for bradrlaw/binit (E2E + a11y only) | Accepted |
| [0040](0040-manual-os-updates-nvidia-hold.md) | Manual OS updates only, NVIDIA driver held, checked kernel upgrades | Accepted |
| [0041](0041-comfyui-0.48-upgrade.md) | Main ComfyUI tree (open + secure) v0.30.1 → v0.48.2, new venv, fp16 H3 node ported + tracked | Accepted |
| [0042](0042-qwen4-35b-a3b-evaluation.md) | Qwen4-35B-A3B evaluation; promoted to `chat` 2026-12-13 (Qwen3.6-35B-A3B retired) | Accepted |
| [0043](0043-llama-cpp-b13237-update.md) | Update llama.cpp from b11819 to b13237 (Qwen4 support, GDN prefill 3-4x, no flag changes) | Accepted |
| [0044](0044-retire-coder-next-flash-agentic-coder.md) | Retire `coder-next`; `flash` is the long-running agentic coder and plan-build's default implementer | Accepted |
| [0045](0045-retire-gemma-comparison-slots-agentic-on-chat.md) | Retire the Gemma comparison slots (`gemma-31b`, `gemma-26b`); `agentic` mode pools on Qwen4 `chat` P=8 | Accepted |
| [0046](0046-small-qwen4-experts-in-ram.md) | `small` becomes Qwen4-35B-A3B on the idx0 Titan X with routed experts in host RAM (`--cpu-moe`), thinking off, 128k | Accepted |
| [0047](0047-chat-uncensored-qwen4-heretic-v3.md) | `chat-uncensored` becomes Qwen4-35B-A3B Heretic v3 UD-Q4_K_XL (replaces the Qwen3.6 heretic Q6 `chat-uncensored-q6`) | Accepted |
| [0048](0048-gpu-preflight-comfyui-release-on-request.md) | llama-swap launches models through `gpu-preflight.py`, which asks an idle ComfyUI to release its cached models on that card (fails fast if it's rendering) | Accepted |
| [0049](0049-qwen-image-fp16-fix-node.md) | Exact-math fp16 fix node for Qwen-Image(-Edit) so the `--fp16-unet` toggle stops rendering black (~3-4× faster than fp32) | Accepted |
| [0050](0050-comfyui-mcp-audiences-from-saved-workflows.md) | ComfyUI MCP tools per audience: workflows saved in `mcp/family` / `mcp/owner` auto-export (headless frontend) to the open / secure bridge; OWUI group grants | Accepted |
| [0051](0051-comfyui-mcp-workflow-json-tools.md) | Generic ComfyUI workflow-JSON MCP tools (`list/get/run_workflow_json`): clients edit a saved workflow's API graph (family: values only) or send a whole graph (owner); file inputs by URL, empty loaders pruned, pre-flight model check | Accepted |
| [0052](0052-gpu-lease-ai-toolkit-mcp.md) | GPU lease for ai-toolkit training (card picked on the status page, its LLM paused while a job runs) + ai-toolkit MCP bridge (our griptape fork, `:9002`, mcpo-only) | Accepted |
| [0053](0053-seedvr2-vae-bounded-conv3d.md) | Patch ComfyUI's SeedVR2 VAE so each conv3d stays under 2^31 elements (cuDNN 9.1 on V100 stalls above that; the upscale hung 2 h+, now 158 s) | Accepted |
| [0054](0054-krea2-fp16-training-v100.md) | Patch ai-toolkit for Krea 2 fp16 training on the V100s: fp32 residual stream (no NaN steps), expanded K/V heads (efficient SDPA instead of math), dynamic loss scaling (stock fp16 LoRAs barely learned); ~4× faster than bf16 | Accepted |
| [0055](0055-private-terms-guard.md) | Local git hooks block private names (personal LoRA/trigger/dataset/job names, LoRA file names) from commits, pushes and PR text; terms come only from untracked sources | Accepted |
| [0056](0056-minimax-h3-training-v100.md) | Patch ai-toolkit so MiniMax-H3 LoRAs train on the V100s: bf16 ConvRot Triton kernels fall back to torch below sm_80, fp16 overflow fixes (fp32 residual + condition_proj, x/K rescale), skip no-gradient steps; fp16 ~2.5× faster than bf16 | Accepted |
| [0057](0057-comfyui-text-generate-v100.md) | ComfyUI fused quantized linear returns the activation dtype (`ops.py` patch), so activation-quantized LLMs in Generate Text no longer crash fp32 generation on the V100s | Accepted |
| [0058](0058-h3-multishot-trailer-pipeline.md) | Multi-shot H3 videos: cloned-voice TTS on the Titan X locked into each shot's audio latent, MMAudio foley, scripted cut (`scripts/h3_trailer.py`) | Accepted |
| [0059](0059-small-uncensored-qwen4-heretic.md) | `small-uncensored` becomes Qwen4-35B-A3B Heretic v3 with its experts in host RAM (same layout as `small`), replacing Gemma-4-12B at 32k | Accepted |
| [0060](0060-manual-serving-mode.md) | `manual` serving mode: the owner loads/unloads a model per GPU and it stays until changed; other requests are refused | Accepted |

## Template
Copy [`template.md`](template.md) for new records.

# ADR-0018: GPU upgrade evaluation — 16/24/32 GB cards, arch→CUDA→feature→bandwidth→chassis-fit

- **Status:** Accepted (evaluation record — no purchase committed)
- **Date:** 2026-07-27
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
The Tesla P100 died (ADR-0017) and a 12 GB GTX Titan X (Maxwell **sm_52**) is a
temporary idx0 stopgap. The owner is weighing a permanent replacement / additional
card and asked, across the 16/24/32 GB tiers: what's newer than the V100s, does a
new card force **CUDA 13**, and would it unlock newer model formats / attention
(fp8, INT8/INT4 quant, **NVFP4/FP4**, FlashAttention-3, SageAttention-3)?

Fixed constraints that shape the answer (see also ADR-0002/0003/0009, memories):
- **One system-wide driver.** R580 (`580.173.02`) already advertises **CUDA 13.0**
  runtime *and* still supports Maxwell/Pascal/Volta → the driver is **not** the gate.
- **CUDA *toolkit* is the gate, per-build.** CUDA 13 **dropped sm_52/60/70**, so a
  CUDA-13-compiled binary **cannot target the Titan X or the V100s**. CUDA 12.9 still
  builds for sm_52/60/70 **and** supports Ampere (sm_86) / Ada (sm_89). Only
  **Blackwell (sm_120)** *requires* CUDA 13.
- **Chassis/thermal ethos:** AZZA Solano full-tower, blower/shroud-cooled cards on
  dedicated fans, power-capped ~175–200 W for longevity/noise (V100s at 175 W,
  HBM throttles ~85 °C). Open-air triple-slot 300–575 W cards fight this hard.
- **PCIe:** all PEG ports cap **x8** (no x16 available; V100s bifurcated x8/x8 off
  root port 00:03; idx0/bus01 slot trains x4). Single-GPU inference is unaffected.
- **Bandwidth reference:** the served V100s are **HBM2 ~900 GB/s**. LLM decode is
  bandwidth-bound, so "newer" ≠ "faster" unless bandwidth ≥ ~900 GB/s.
- **Ecosystem is CUDA-only** (llama.cpp CUDA build, Nunchaku, SageAttention,
  ComfyUI fp8 paths). AMD ROCm cards (e.g. W7800 32 GB) break the stack (Nunchaku
  has no ROCm) → excluded.

### Feature → hardware/toolchain gates (the core matrix)
| Capability | Min arch | Toolchain | On current V100/Titan? |
|---|---|---|---|
| FP16/BF16 tensor cores | Volta sm_70 | CUDA 12.x | V100 yes; Titan (sm_52) no |
| INT8 tensor GEMM (IMMA, `torch._int_mm`) | **Turing sm_75** | CUDA 12.x | **No** (Volta TC is FP16-only) |
| INT8/INT4 quant (INT8-Toolkit `convrot`, Nunchaku SVDQuant INT4) | sm_75+ (best sm_86/89) | CUDA 12.x | No |
| Native **fp8** + **FlashAttention-2** + **SageAttention-2** | **Ada sm_89** | CUDA 12.x | No |
| **FlashAttention-3** (TMA/WGMMA/native fp8) | **Hopper sm_90** (datacenter) | CUDA 13 | No — not buyable in a consumer card |
| **NVFP4 / FP4** weights **and** **SageAttention-3** FP4 attention | **Blackwell sm_120** | **CUDA 13 + newest cuDNN** | No |

Key takeaways: (1) "FlashAttention isn't a CUDA feature" — it's separate kernels
(Dao-AILab lib + cuDNN fused attention) gated by **arch**; the toolkit only lets the
newest kernels compile/dispatch. (2) **Ada gains nothing from CUDA 13** — its ceiling
(FA2 + SageAttn-2 + fp8 + INT8/INT4) is fully available on **CUDA 12.9**. (3) The
entire **FP4 tier — NVFP4 quant *and* SageAttention-3 attention — is one gate:
Blackwell + CUDA 13.**

## Decision
**Record the evaluation; do not commit a purchase.** Guidance captured for when the
owner decides:

1. **Default replacement for the idx0 Titan-X slot = a blower Ampere/Ada card on
   CUDA 12.9, no toolchain change.** Preferred picks by VRAM:
   - **16 GB → RTX A4000** (single-slot, 140 W, sm_86; retires the Maxwell card,
     transforms ComfyUI with INT8/INT4 + FA2; cleanest physical/power fit).
   - **24 GB → RTX A5000** (2-slot blower, 230 W, sm_86) — more headroom, same fit.
   - Add **`86`/`89`** to `CMAKE_CUDA_ARCHITECTURES` (currently `52;60;61;70`) and
     rebuild llama.cpp once; one unified binary still spans all cards.
2. **Only pursue Blackwell (sm_120) if NVFP4 / FP4-attention is an explicit goal.**
   Cheapest on-ramp = **RTX 5060 Ti 16 GB (~$429)**. *(Prices and this pick are
   superseded by the 2026-12-24 addendum below.)* Run ComfyUI on that card from a
   **separate CUDA-13 PyTorch venv**, `CUDA_VISIBLE_DEVICES`-pinned; the native
   llama.cpp V100 stack stays on CUDA 12.9. Two toolchains coexist under the one R580
   driver. This is tolerable *because* ComfyUI is a self-contained per-GPU process —
   it would be far more painful for the unified llama.cpp binary.
3. **A 24 GB card is not a V100 upgrade** (less VRAM than the existing 32 GB V100s) —
   treat 16/24 GB cards as **Titan-X replacement / ComfyUI + `fast`-model** cards.
   Only **32 GB** matches V100 capacity, and only **GDDR7 Blackwell** 32 GB beats
   V100 bandwidth (pulling into CUDA 13).

### Reference tables (bandwidth vs V100 ~900 GB/s; prices: see the 2026-12-24 snapshot)
**16 GB** — cheapest tier, best chassis fit, cheapest NVFP4 entry:
| Card | Arch | BW GB/s | Power | Form | CUDA |
|---|---|---|---|---|---|
| **RTX A4000** | Ampere 86 | 448 | 140 W | 1-slot blower | 12.9 |
| RTX 2000 Ada | Ada 89 | 224 | 70 W | 1-slot | 12.9 |
| RTX 4060 Ti 16G | Ada 89 | 288 | 165 W | 2-slot | 12.9 |
| RTX 4070 Ti Super | Ada 89 | 672 | 285 W | 3-slot OA | 12.9 |
| RTX 4080/Super | Ada 89 | 717–736 | 320 W | 3-slot OA | 12.9 |
| **RTX 5060 Ti 16G** | Blackwell 120 | 448 | 180 W | 2-slot | **13** |
| RTX 5070 Ti | Blackwell 120 | 896 ✅ | 300 W | 3-slot OA | **13** |
| RTX 5080 | Blackwell 120 | 960 ✅ | 360 W | 3-slot OA | **13** |

**24 GB** — Titan-X replacement w/ headroom (still < V100 32 GB):
| Card | Arch | BW GB/s | Power | Form | CUDA |
|---|---|---|---|---|---|
| RTX 3090 | Ampere 86 | 936 ✅ | 350 W | 3-slot OA | 12.9 |
| RTX 4090 | Ada 89 | 1008 ✅ | 450 W | 3-slot OA | 12.9 |
| **RTX A5000** | Ampere 86 | 768 | 230 W | 2-slot blower | 12.9 |
| RTX 4500 Ada | Ada 89 | 672 | 210 W | 2-slot blower | 12.9 |
| A10 | Ampere 86 | 600 | 150 W | 1-slot passive | 12.9 |
| L4 | Ada 89 | 300 | 72 W | 1-slot passive | 12.9 |
| RTX PRO 4000 Blackwell | Blackwell 120 | ~672* | ~140–275*W | 2-slot | **13** |

**32 GB** — only tier matching V100 capacity:
| Card | Arch | BW GB/s | Power | Form | CUDA |
|---|---|---|---|---|---|
| RTX 5000 Ada | Ada 89 | 576 ⚠️ | 250 W | 2-slot blower | 12.9 |
| RTX PRO 4500 Blackwell | Blackwell 120 | ~900+* | ~200 W | 2-slot blower | **13** |
| RTX 5090 | Blackwell 120 | 1790 ✅ | 575 W | 3-slot OA | **13** |

\* preliminary / not fully verified. OA = open-air. Note **V100S 32 GB / GV100 are
still Volta** (not newer); A100 = 40/80 GB; RTX PRO 5000 Blackwell = 48 GB.

## Consequences
- Positive: any Ampere/Ada pick retires the crippled Maxwell Titan X, unlocks the
  fp8/INT8/INT4 + FA2/SageAttn-2 ComfyUI stack, and stays on the existing CUDA 12.9
  unified build (one-line arch add). Clear, cheap, low-risk.
- Negative / trade-offs: **the recurring tension** — server-friendly blower cards are
  bandwidth-compromised (all < V100's 900 GB/s); the cards that beat the V100 are hot
  open-air 300–575 W parts that fight the cooling/power ethos. And the whole FP4 tier
  costs a second (CUDA-13) toolchain.
- Follow-ups / things to watch: if Blackwell is chosen, add a CUDA-13 ComfyUI venv
  (per-GPU pin) and a build note; re-verify PRO 4000/4500 Blackwell specs (marked \*)
  at purchase time; confirm the idx0 x8 slot trains as expected; update
  `gpu-fan-control.config.json` (blower card rejoins a PWM curve; drop `monitor_only`)
  and `power_limits`; rebuild llama.cpp with the added arch and restore MTP draft only
  on sm_70+ cards (Maxwell MTP crash per ADR-0017).

## Alternatives considered
- **Go straight to CUDA 13 for the whole box** — rejected; drops sm_52/60/70, orphaning
  the V100s and Titan X. CUDA 12.9 + R580 already runs a CUDA-13 binary side-by-side
  when a Blackwell card warrants it (ADR-0002/0003 stand).
- **RTX 5090 (32 GB, 1.79 TB/s)** — fastest and 2× V100 bandwidth, but 575 W triple-slot
  open-air; incompatible with the blower/power-cap chassis without a cooling/PSU
  rebuild. Deferred.
- **RTX 5000 Ada (32 GB)** — matches V100 *capacity* on CUDA 12.9, but 576 GB/s is
  **below** the V100 it would pair with → a decode downgrade; value is features, not
  speed. Only if fp8/features at 32 GB with zero toolchain change is the priority.
- **AMD Radeon PRO W7800 (32 GB, ROCm)** — rejected; breaks the CUDA-only stack
  (Nunchaku/SageAttention/llama.cpp CUDA build).
- **Used RTX 3090/4090 (24 GB, ≥900 GB/s)** — best raw decode-per-dollar, but
  open-air 350–450 W; only if bandwidth outweighs chassis/power fit.

## Addendum 2026-12-24: price snapshot, toolchain correction, revised picks

**The recommendations in this addendum are tied to the prices below.** GPU prices
have roughly doubled to tripled since July (the July text assumed a ~$429 RTX 5060 Ti).
If the market moves by more than ~25 %, re-run the sweep before buying.

### Price snapshot (USD, US market, 2026-12-24)
"Used" is the typical eBay **sold** price incl. shipping over the last 14–30 days
(gpusold.com, data to Dec 22–23). "New" is retail (Newegg, Best Buy, B&H, Micro
Center, Amazon via best-gpu.com / gpuprix.com, Dec 5–24). Confidence is Low where
fewer than ~15 sales a month exist or sources disagree. Owner-reported prices from
the same week are in the last column; all of them agree with the sweep.

| Card | VRAM | BW GB/s | Power / form | New | Used (typical) | Conf. | Owner saw |
|---|---|---|---|---|---|---|---|
| RTX 2000 Ada | 16 | 224 | 70 W, 2-slot LP | $889 | $707 | High | |
| RTX 4060 Ti 16G | 16 | 288 | 165 W, 2-slot OA | discontinued | $680 | Med | |
| **RTX 5060 Ti 16G** | 16 | 448 | 180 W, 2-slot OA | **$800–889** | $750 | High | $770–900 new |
| **RTX A4000** | 16 | 448 | 140 W, 1-slot blower | $1,020 | **$957** | High | $900–950 used |
| RTX 4070 Ti Super | 16 | 672 | 285 W, 3-slot OA | ~$1,080 (disc.) | $1,040 | Med | |
| RTX 4080 / Super | 16 | 717–736 | 320 W, 3-slot OA | $1,600–2,299 (S) | $1,235 / $1,275 | Med | |
| RTX 5070 Ti | 16 | 896 | 300 W, 3-slot OA | $1,200–1,649 | $1,325 | High | |
| RTX 5080 | 16 | 960 | 360 W, 2–3.5-slot | $1,900–2,499 | $1,800 | High | |
| Tesla P100 16G | 16 | 732 | 250 W, passive | — | $232 | Med-High | ~$250 used |
| Tesla V100 16G PCIe | 16 | 900 | 250 W, passive | — | $389 | Med | |
| RTX 4000 Ada | 20 | 360 | 130 W, 1-slot blower | $1,899–1,985 | $1,299 | Med-High | |
| RTX 3090 | 24 | 936 | 350 W, 3-slot OA | old stock only | $1,700 | High | |
| RTX A5000 | 24 | 768 | 230 W, 2-slot blower | ~$3,095 | $2,125 | Med / Low new | |
| RTX 4500 Ada | 24 | 432 | 210 W, 2-slot blower | $2,750–3,099 | ~$2,000–2,650 | Low-Med | |
| **RTX PRO 4000 Blackwell** | 24 | 672 | 140 W, 1-slot blower | $2,654–3,399 | $2,558 | Med | |
| A10 | 24 | 600 | 150 W, passive | n/a | asks $3,499+ | Low | |
| L4 | 24 | 300 | 72 W, LP passive | $2,492–4,410 | ~$3,700 | Low | |
| RTX 4090 | 24 | 1008 | 450 W, 3–3.5-slot OA | $4,549–4,999 | $3,182 | High | |
| **Tesla V100 32G PCIe** | 32 | 900 | 250 W, passive | refurb $1,100–1,300 | **$960** | Med | ~$1,000 used |
| **RTX PRO 4500 Blackwell** | 32 | 896 | 200 W, 2-slot blower | $4,100–5,199 | $3,904 | Med | |
| RTX 5000 Ada | 32 | 576 | 250 W, 2-slot blower | $4,820–4,864 | ~$4,425 | Med-Low | |
| RTX 5090 | 32 | 1792 | 575 W, 2–3.5-slot | $7,000–8,999 | $6,546 | High | $6,000+ |
| RTX A6000 | 48 | 768 | 300 W, 2-slot blower | $4,480–4,900 | $4,300 | High | |
| RTX PRO 5000 Blackwell | 48 | 1344 | 300 W, 2-slot blower | $9,500–9,599 | ~$6,100–7,000 | Med-Low | |
| RTX 6000 Ada | 48 | 960 | 300 W, 2-slot blower | $8,489–9,450 | $6,975 | Med-High | |
| RTX PRO 6000 Blackwell | 96 | 1792 | 300 W Max-Q blower / 600 W | $13,500 (Max-Q) – $20,000 | $14,712 | High | |

OA = open-air, LP = low-profile. The PRO 4000/4500 Blackwell specs (marked \* above)
are now verified against NVIDIA datasheets: PRO 4000 = 24 GB GDDR7, 672 GB/s, 140 W,
**single-slot** blower; PRO 4500 = 32 GB GDDR7, 896 GB/s, 200 W, 2-slot blower.
Caveats: eBay "V100 32GB" mixes PCIe cards with cheaper SXM2 modules ($330–750; the
figure above appears to be PCIe). A10/L4 data is sparse and noisy. Amazon "new" prices
for the 4080 and A5000 below used prices are probably renewed listings and were ignored.

Main sources (accessed 2026-12-24): `gpusold.com/gpu/<card>` (eBay sold),
thebenchmarque.com GPU street-price index 2026-12, compute-market.com "GPU prices 2026",
best-gpu.com/us, gpuprix.com/us, gpupoet.com (December eBay asks), bhphotovideo.com,
NVIDIA RTX PRO 4000/4500 Blackwell datasheets.

### Correction: Blackwell does not need a separate toolchain here
The Context and Decision 2 say sm_120 *requires* CUDA 13. That was wrong for this box:
- The installed **CUDA 12.9** `nvcc --list-gpu-arch` includes `compute_120` **and**
  `compute_52/60/70` (sm_120 arrived in CUDA 12.8). One llama.cpp build can add `120`
  to `CMAKE_CUDA_ARCHITECTURES` next to `52;60;61;70`, exactly like `86`/`89`.
- The production ComfyUI venv (`venvs/comfyui-048`, torch 2.8.0+cu128) already ships
  kernels for **sm_70 and sm_120** (`torch.cuda.get_arch_list()`), so a Blackwell card
  can join the same ComfyUI install; no CUDA-13 venv is needed for the base stack.
- Still to verify at purchase: whether the NVFP4 / SageAttention-3 kernels the owner
  wants ship for cu128 or need a cu130 wheel. That, not the base toolchain, is the
  remaining FP4 gate.
- **ai-toolkit is the exception:** its venv is pinned to torch 2.6.0+cu124 (ADR-0020
  addendum 2026-12-16), whose arch list stops at sm_90. Training on a Blackwell card
  needs that pin lifted (and the torch-2.6 patches re-checked).

### Revised picks at these prices
1. **idx0 Titan X replacement, 16 GB → RTX 5060 Ti 16 GB (new, ~$800–889)** replaces the
   used RTX A4000 as the default. Same 448 GB/s, but it is cheaper than a used A4000
   (~$957), comes new with a warranty, and adds Ada/Blackwell features (fp8, INT8/INT4,
   FA2/SageAttention-2, NVFP4 entry), with no toolchain change per the correction above.
   Costs to accept: 2-slot open-air (it warms the case; cap it at ~150 W), idx0's slot
   trains Gen3 x4, 16 GB is tight for the largest image/video models (NVFP4 H3 ≈ 17 GB
   does not fit), and ai-toolkit can't train on it until the torch pin moves.
   Pick the **A4000** instead only if single-slot blower fit matters more than features.
2. **Skip at these prices:** RTX 2000 Ada (224 GB/s), 4060 Ti 16G (288 GB/s, discontinued),
   RTX 4000 Ada (20 GB, 360 GB/s for ~$1,300), A5000 (similar money to a PRO 4000 Blackwell
   for older silicon and 90 W more), 4500 Ada, A10/L4 (sparse, overpriced), RTX 5000 Ada
   (dominated by the PRO 4500 Blackwell), and the RTX 5090 (~$6.5k, 575 W; still deferred).
3. **24 GB, best chassis fit → RTX PRO 4000 Blackwell (~$2,560 used / $2,650+ new).**
   Single-slot 140 W blower, so it fits the blower/power-cap ethos, but it is about 3× a
   5060 Ti for +8 GB. The used **RTX 3090 (~$1,700)** remains the bandwidth-per-dollar
   choice if a 350 W open-air card is acceptable.
4. **32 GB capacity, cheapest → another used V100 32 GB PCIe (~$960).** Same as the
   served cards (900 GB/s, one-binary, MTP) but no new features (sm_70 dead end), passive
   (needs a blower shroud like idx1/idx2), and 250 W. It does not fit the idx0 slot's
   role as the "new features" card.
5. **32 GB with V100 bandwidth and every feature → RTX PRO 4500 Blackwell (~$3,900 used /
   $4,100+ new).** 896 GB/s, 200 W, 2-slot blower: the only card on the list that matches
   a V100 on capacity and bandwidth inside the current cooling design. The long-term
   upgrade if budget allows.

The dead P100's ~$232 resale value only applies to working cards; it does not change
these picks.

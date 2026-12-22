#!/usr/bin/env bash
# install-ai-toolkit.sh — reproducible install of ostris/ai-toolkit on this box.
#
# WHY THIS SCRIPT EXISTS
# ----------------------
# ai-toolkit's own installer (the "AI Toolkit Manager", and its manual
# requirements) pins **torch 2.13.0 + cu130** (CUDA 13.0) aimed at Blackwell/
# sm120. CUDA 13.x wheels DROP the sm_70 (Volta) and sm_60 (Pascal) GPU kernels,
# so the stock install will not run on this server's Tesla V100s — you'd get
# "CUDA error: no kernel image is available for execution on the device".
#
# This script installs the tool against the **cu124 / torch 2.6.0** wheel (the
# exact build ComfyUI already runs here, whose kernel list includes sm_70/sm_60),
# and reconciles the handful of torch-version-locked deps to that line.
#
# It is idempotent-ish: safe to re-run to repair/update the environment.
# Requires: git, python3.12, node>=20, npm, sqlite3 (all already present). No sudo.
#
# UPGRADING: it checks out AITK_REF, a commit tested here (staged in a separate
# clone first, like llama.cpp). To move to a newer upstream, stage it, then bump the
# default below. Stop the service first (the build rewrites ui/.next under it):
#   sudo systemctl stop ai-toolkit-ui && /srv/ai/scripts/install-ai-toolkit.sh \
#     && sudo systemctl start ai-toolkit-ui
# Roll back: AITK_REF=<previous commit> with the same command (the DB is backed up).
set -euo pipefail

AI_ROOT="/srv/ai"
REPO="${AITK_REPO:-${AI_ROOT}/ai-toolkit}"   # override only to stage an upgrade in a separate clone
VENV="${AI_ROOT}/venvs/ai-toolkit"
TORCH_INDEX="https://download.pytorch.org/whl/cu124"
# v0.14.3, staged 2026-12-16 (previous: f4e9130, v0.12.8)
AITK_REF="${AITK_REF:-012d09f68}"

if [[ "${REPO}" == "${AI_ROOT}/ai-toolkit" && -d "${REPO}/.git" ]] && systemctl is-active --quiet ai-toolkit-ui \
   && [[ "${AITK_ALLOW_RUNNING:-0}" != 1 ]]; then
  echo "ai-toolkit-ui is running; stop it first: sudo systemctl stop ai-toolkit-ui" >&2
  exit 1
fi

echo "==> 1/7 clone (or update) the repo, at ${AITK_REF}"
if [[ ! -d "${REPO}/.git" ]]; then
  git clone --recurse-submodules https://github.com/ostris/ai-toolkit.git "${REPO}"
else
  git -C "${REPO}" fetch --quiet origin
  if [[ -f "${REPO}/aitk_db.db" ]]; then
    backup="${REPO}/aitk_db.db.bak-$(git -C "${REPO}" rev-parse --short HEAD)-$(date -u +%Y%m%dT%H%M%SZ)"
    sqlite3 "${REPO}/aitk_db.db" ".backup '${backup}'"
    chmod 600 "${backup}"   # it holds the HF token
    echo "    DB backed up to ${backup}"
  fi
fi
# -f drops our previous torch-2.6 patch (re-applied in step 5); untracked files stay
git -C "${REPO}" checkout --quiet -f --detach "${AITK_REF}"
git -C "${REPO}" submodule update --init --recursive
echo "    at $(git -C "${REPO}" log -1 --format='%h %ad' --date=short) ($(sed -n 's/^VERSION = //p' "${REPO}/version.py"))"

echo "==> 2/7 create venv (python3-venv is not installed system-wide, so use"
echo "        --without-pip + get-pip.py, matching the ComfyUI venv on this box)"
if [[ ! -x "${VENV}/bin/python" ]]; then
  python3 -m venv --without-pip "${VENV}"
  curl -sS https://bootstrap.pypa.io/get-pip.py -o /tmp/get-pip.py
  "${VENV}/bin/python" /tmp/get-pip.py
  rm -f /tmp/get-pip.py
fi
"${VENV}/bin/pip" install --upgrade pip wheel setuptools

echo "==> 3/7 install the sm_70-capable torch (cu124 / 2.6.0), NOT the cu130 pin"
"${VENV}/bin/pip" install --no-cache-dir \
  torch==2.6.0 torchvision==0.21.0 torchaudio==2.6.0 --index-url "${TORCH_INDEX}"
# hard-verify Volta kernels are present before continuing
"${VENV}/bin/python" - <<'PY'
import torch, sys
assert torch.__version__.startswith("2.6.0+cu124"), torch.__version__
assert "sm_70" in torch.cuda.get_arch_list(), torch.cuda.get_arch_list()
print("torch OK:", torch.__version__, "arch:", torch.cuda.get_arch_list())
PY

echo "==> 4/7 reconcile torch-version-locked deps to the 2.6.0 line, then install"
cd "${REPO}"
# constraints: prevent any transitive dep from silently pulling a newer (sm_70-
# less) torch back in — the pollution trap.
cat > constraints_v100.txt <<'EOF'
torch==2.6.0
torchvision==0.21.0
torchaudio==2.6.0
EOF
# requirements_v100.txt = upstream base with only the torch-locked pins moved to
# the torch-2.6 releases: torchao 0.9.0 and torchcodec 0.3.0 (upstream: 0.10.0 / 0.15.0).
sed -E -e 's/^torchao==.*/torchao==0.9.0/' \
       -e 's/^torchcodec==.*/torchcodec==0.3.0/' \
    requirements_base.txt > requirements_v100.txt
grep -qx 'torchao==0.9.0' requirements_v100.txt && grep -qx 'torchcodec==0.3.0' requirements_v100.txt \
  || { echo "torchao/torchcodec pin not found in requirements_base.txt; re-check" >&2; exit 1; }
echo "scipy==1.12.0" >> requirements_v100.txt   # from upstream requirements.txt
"${VENV}/bin/pip" install --no-cache-dir -r requirements_v100.txt -c constraints_v100.txt

echo "==> 5/7 patch custom_op signatures torch 2.6 rejects (list[...] -> typing.List), Krea 2 fp16, MiniMax-H3 V100"
python3 "${AI_ROOT}/scripts/patch-ai-toolkit-torch26.py" "${REPO}"
python3 "${AI_ROOT}/scripts/patch-ai-toolkit-torch26.py" --check "${REPO}" >/dev/null
# fp16 LoRA training (Krea 2 speed + NaN fixes, loss scaling; ADR-0054). Optional: bf16 jobs don't need it, so an
# upstream change that moves its anchors only warns (fp16 jobs are then unsafe: use bf16).
if ! python3 "${AI_ROOT}/scripts/patch-ai-toolkit-krea2-fp16.py" "${REPO}"; then
  echo "    WARNING: Krea 2 fp16 patch not applied; re-check its anchors (ADR-0054)" >&2
fi
# MiniMax-H3 on V100 (ADR-0056): bf16 ConvRot Triton kernels -> torch fallback, fp16 overflow fixes. Optional too.
if ! python3 "${AI_ROOT}/scripts/patch-ai-toolkit-h3-v100.py" "${REPO}"; then
  echo "    WARNING: MiniMax-H3 V100 patch not applied; re-check its anchors (ADR-0056)" >&2
fi

echo "==> 6/7 point the UI worker at our venv (it looks for TOOLKIT_ROOT/venv)"
ln -sfn "${VENV}" "${REPO}/venv"
# The UI is reachable from the LAN + tailnet and /api/settings returns the HF token,
# so require a login token (the UI asks for it once per browser).
if [[ ! -f "${REPO}/ui.env" ]] || ! grep -q '^AI_TOOLKIT_AUTH=.' "${REPO}/ui.env"; then
  ( umask 077; echo "AI_TOOLKIT_AUTH=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')" >> "${REPO}/ui.env" )
  echo "    created AI_TOOLKIT_AUTH in ${REPO}/ui.env (the UI login token)"
fi

echo "==> 7/7 build the web UI (node deps -> prisma sqlite db -> next build)"
cd "${REPO}/ui"
npm run install_deps
npm run update_db     # prisma generate + db push -> creates ../../aitk_db.db
npm run build         # tsc worker + next build

cat <<'EOF'

Done. To run the UI (port 8675):
  - one-off (foreground):  cd /srv/ai/ai-toolkit/ui && npm run start
  - as a service:          install scripts/ai-toolkit-ui.service (needs sudo):
      sudo cp /srv/ai/scripts/ai-toolkit-ui.service /etc/systemd/system/
      sudo systemctl daemon-reload
      sudo systemctl enable --now ai-toolkit-ui

NOTES
  - VIDEO/AUDIO training (Wan, MiniMax-H3, Ace-Step) additionally needs system
    FFmpeg for torchcodec:  sudo apt install ffmpeg
    (Image LoRA training — FLUX.1/SDXL/etc. — works without it; torchcodec is
    imported lazily only when a video/audio dataset is loaded.)
  - The UI login token is AI_TOOLKIT_AUTH in /srv/ai/ai-toolkit/ui.env (mode 600)
  - The very newest models (FLUX.2, cu130-era stacks) may not train on Volta;
    core FLUX.1 / SDXL / SD1.5 / Qwen-Image LoRA training is the supported path.
EOF

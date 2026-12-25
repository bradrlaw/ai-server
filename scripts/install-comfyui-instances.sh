#!/usr/bin/env bash
# install-comfyui-instances.sh — switch ComfyUI from a single instance to two:
#   * comfyui-open.service   — no auth,  V100 #1 (idx1), :8188  (MCP + Open WebUI + open canvas)
#   * comfyui-secure.service — password, V100 #2 (idx2), :8189  (private canvas, ComfyUI-Login)
#
# Shared: models/, custom_nodes/, --user-directory (workflows + settings).
# Separate: output/input/temp dirs (asset isolation between the two instances).
#
# Run with sudo:  sudo /srv/ai/scripts/install-comfyui-instances.sh
set -euo pipefail

SRC=/srv/ai/scripts
DEST=/etc/systemd/system
COMFY=/srv/ai/comfyui

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root:  sudo $0" >&2
  exit 1
fi

echo "==> Sanity checks"
for f in comfyui-open.service comfyui-secure.service comfyui-secure-extra-paths.yaml comfyui-free-gpu-node.py comfyui-minimax-h3-fp16-node.py comfyui-qwen-image-fp16-node.py comfyui-foley-node.py; do
  [[ -f "$SRC/$f" ]] || { echo "missing $SRC/$f" >&2; exit 1; }
done
# Both units run ComfyUI 0.48 from this venv (ADR-0041); venvs/comfyui is the
# 0.30.1 rollback venv.
[[ -x /srv/ai/venvs/comfyui-048/bin/python ]] || { echo "missing venv /srv/ai/venvs/comfyui-048" >&2; exit 1; }
[[ -d "$COMFY/custom_nodes_secure/ComfyUI-Login" ]] || {
  echo "ComfyUI-Login not found in $COMFY/custom_nodes_secure — run the (non-sudo) setup first." >&2; exit 1; }
for d in output-open input-open temp-open output-secure input-secure temp-secure user; do
  [[ -d "$COMFY/$d" ]] || { echo "missing dir $COMFY/$d" >&2; exit 1; }
done

echo "==> Keeping ComfyUI-Login secrets private (login/, user/, plugin dir -> 0700, brad only)"
# The first line of login/PASSWORD (the bcrypt hash) doubles as the API bearer
# token, and ComfyUI-Login logs it on every start (journal + user/comfyui_<port>.log).
# The plugin would create login/ with the default umask (0755) and recreates
# PASSWORD as 0644 after a reset, so the 0700 dirs are the lasting protection.
install -d -m 0700 -o brad -g brad "$COMFY/login"
chmod 0700 "$COMFY/user" "$COMFY/custom_nodes_secure/ComfyUI-Login"   # plugin dir holds .secret-key.txt

echo "==> Installing the free_gpu hook (custom node that frees the card before a render)"
# Shared by both instances (one custom_nodes tree).
install -m 0644 -o brad -g brad "$SRC/comfyui-free-gpu-node.py" "$COMFY/custom_nodes/free_gpu.py"

echo "==> Installing the MiniMax-H3 fp16 fix (custom node; active only with --fp16-unet)"
install -m 0644 -o brad -g brad "$SRC/comfyui-minimax-h3-fp16-node.py" "$COMFY/custom_nodes/minimax_h3_fp16_fix.py"

echo "==> Installing the Qwen-Image fp16 fix (custom node; active only with --fp16-unet)"
install -m 0644 -o brad -g brad "$SRC/comfyui-qwen-image-fp16-node.py" "$COMFY/custom_nodes/qwen_image_fp16_fix.py"

echo "==> Installing the foley nodes (Mask Faces For Foley + Audio Remove Voices; MMAudio under dialogue, ADR-0058)"
install -m 0644 -o brad -g brad "$SRC/comfyui-foley-node.py" "$COMFY/custom_nodes/foley_nodes.py"
rm -f "$COMFY/custom_nodes/audio_remove_voices.py"  # old name of foley_nodes.py; both would register AudioRemoveVoices

echo "==> Stopping & disabling the old single-instance comfyui.service (if present)"
systemctl stop    comfyui.service 2>/dev/null || true
systemctl disable comfyui.service 2>/dev/null || true

echo "==> Installing new unit files"
install -m 0644 "$SRC/comfyui-open.service"   "$DEST/comfyui-open.service"
install -m 0644 "$SRC/comfyui-secure.service" "$DEST/comfyui-secure.service"
# The encrypted-volume guard now lives in comfyui-secure.service itself
# (ConditionPathIsMountPoint=/srv/ai/storage). Drop the old hand-installed
# RequiresMountsFor drop-in: it made boot wait 90 s for the locked disk.
LEGACY_DROPIN="$DEST/comfyui-secure.service.d/require-storage.conf"
if [[ -f "$LEGACY_DROPIN" ]]; then
  echo "==> Removing legacy drop-in $LEGACY_DROPIN (guard is in the unit now)"
  rm -f "$LEGACY_DROPIN"
  rmdir --ignore-fail-on-non-empty "$DEST/comfyui-secure.service.d"
fi

echo "==> Reloading systemd, enabling and (re)starting both instances"
systemctl daemon-reload
# enable for boot, then RESTART (not `enable --now`): `--now` only *starts* an
# inactive unit, so on an upgrade where the services are already running it would
# leave the old code + old command line live. restart applies the new unit file
# and reloads the process (picking up the current free_gpu hook).
systemctl enable  comfyui-open.service comfyui-secure.service
systemctl restart comfyui-open.service comfyui-secure.service

echo
echo "==> Status"
systemctl --no-pager --lines=0 status comfyui-open.service comfyui-secure.service || true

cat <<EOF

Done. Two ComfyUI instances are now running:

  OPEN   (no auth) : http://<host>:8188   V100 #1 (idx1)   -> MCP / Open WebUI / open canvas
  LOCKED (password): http://<host>:8189   V100 #2 (idx2)   -> private canvas

NEXT STEP — set the shared password:
  Open  http://<host>:8189/login  in a browser and choose a password on first visit.
  (It is stored bcrypt-hashed at $COMFY/login/PASSWORD, in a brad-only 0700 dir.
   To reset it: sudo /srv/ai/scripts/reset-comfyui-password.sh)

Logs:
  journalctl -u comfyui-open.service   -f
  journalctl -u comfyui-secure.service -f
EOF

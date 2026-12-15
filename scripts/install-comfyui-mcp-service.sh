#!/usr/bin/env bash
# Install the ComfyUI MCP server systemd service(s) (image-gen tools for mcpo/agents).
#
# Two CPU-only bridges run the (vendored) joenorton/comfyui-mcp-server over
# streamable-http, one per ComfyUI instance:
#   comfyui-mcp.service         -> 0.0.0.0:9000 -> native ComfyUI :8188 (OPEN)
#   comfyui-mcp-secure.service  -> :9001, kernel-filtered to localhost + mcpo (via the
#                                  internal `mcp-secure` Docker network, ADR-0026)
#                                  -> native ComfyUI :8189 (SECURE, login-gated)
# mcpo proxies both to Open WebUI + agents (docker/mcpo/config.json: comfyui / comfyui-secure).
# This script also (re)creates mcpo so it joins `mcp-secure`, then runs
# scripts/verify-mcp-lockdown.sh --section secure.
#
# Prereqs:
#   - upstream clone at /srv/ai/src/comfyui-mcp-server (git clone at e0101b2, then
#     `git am /srv/ai/scripts/patches/comfyui-mcp-server-local.patch` for the local fixes)
#   - venv at /srv/ai/venvs/comfyui-mcp with requirements.txt + mcp[cli] installed
#   - Playwright venv at /srv/ai/venvs/browser (browser-fetch MCP; its Chromium converts
#     saved workflows to tools, ADR-0050)
#   - secure bridge only: /srv/ai/comfyui/login/PASSWORD exists (ComfyUI-Login token)
#
# RUN WITH SUDO:  sudo /srv/ai/scripts/install-comfyui-mcp-service.sh
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo."; exit 1; }

SRC=/srv/ai/scripts
PY=/srv/ai/venvs/comfyui-mcp/bin/python
LAUNCH=/srv/ai/scripts/comfyui-mcp-launch.py
CLONE=/srv/ai/src/comfyui-mcp-server
# Saved-workflow folders (ComfyUI Workflows tab: mcp/family, mcp/owner) and the
# generated tool libraries the bridges serve (ADR-0050).
WF_SRC=/srv/ai/comfyui/user/default/workflows/mcp
TOOLS=/srv/ai/var/comfyui-mcp

# sanity checks
[[ -x "$PY" ]]      || { echo "comfyui-mcp venv python missing at $PY"; exit 1; }
[[ -f "$LAUNCH" ]]  || { echo "launcher missing at $LAUNCH"; exit 1; }
[[ -f "$CLONE/server.py" ]] || { echo "upstream clone missing at $CLONE"; exit 1; }
[[ -x /srv/ai/venvs/browser/bin/python ]] || { echo "Playwright venv missing at /srv/ai/venvs/browser"; exit 1; }
install -d -o brad -g brad "$WF_SRC" "$WF_SRC/family" "$WF_SRC/owner" \
  "$TOOLS" "$TOOLS/family" "$TOOLS/owner"

# Install both units: open (:9000) and secure (:9001).
for svc in comfyui-mcp comfyui-mcp-secure; do
  install -m644 "$SRC/$svc.service" "/etc/systemd/system/$svc.service"
done
systemctl daemon-reload
# Bridges are cheap (no GPU) and useful whenever ComfyUI is up — enable at boot.
for svc in comfyui-mcp comfyui-mcp-secure; do
  systemctl enable "$svc.service"
  systemctl restart "$svc.service"
done

sleep 4
for svc in comfyui-mcp comfyui-mcp-secure; do
  systemctl --no-pager --full status "$svc.service" | head -12
  echo
done

# mcpo does not retry backends that were down at its startup, so bounce it now that
# the :9000/:9001 services are up to (re)establish the 'comfyui'/'comfyui-secure'
# connections. `up -d` (not just restart) so compose creates the internal `mcp-secure`
# network and recreates mcpo whenever its network attachments changed — the secure
# bridge only admits mcpo over that network. No --no-deps: mcpo-init must run first to
# chown mcpo's HOME volume for its non-root uid (ADR-0007 2026-10-15 addendum). Run as the
# repo owner so it uses brad's docker/compose context.
if command -v docker >/dev/null 2>&1; then
  sudo -u brad sh -lc 'cd /srv/ai/docker && docker compose up -d mcpo' || \
    sudo -u brad sh -lc 'cd /srv/ai/docker && docker compose restart mcpo' || \
    echo "NOTE: could not update mcpo automatically — run: cd /srv/ai/docker && docker compose up -d mcpo"
fi

echo
echo "ComfyUI MCP bridges (streamable-http, NO auth on the bridges themselves):"
echo "  open   -> http://<host>:9000/mcp  (ComfyUI :8188; LAN/Tailscale reachable)"
echo "  secure -> :9001/mcp  (ComfyUI :8189, login-gated; bridge injects the token)"
echo "            reachable ONLY from localhost + mcpo (http://172.31.250.1:9001/mcp) — ADR-0026"
echo "Logs:    journalctl -u comfyui-mcp -f   |   journalctl -u comfyui-mcp-secure -f"
echo "Restart: sudo systemctl restart comfyui-mcp comfyui-mcp-secure"
echo "mcpo:    exposed to Open WebUI/agents via docker/mcpo/config.json (comfyui / comfyui-secure entries)."

echo
echo "Verifying the secure-bridge lockdown (scripts/verify-mcp-lockdown.sh --section secure)..."
if ! sudo -u brad /srv/ai/scripts/verify-mcp-lockdown.sh --section secure; then
  echo "WARNING: lockdown verification FAILED — see the FAIL lines above."
  exit 1
fi

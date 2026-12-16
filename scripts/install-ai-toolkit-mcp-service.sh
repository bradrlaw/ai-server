#!/usr/bin/env bash
# Install the ai-toolkit MCP bridge as a native systemd service (:9002, endpoint /mcp,
# mcpo-only through the mcp-secure network, ADR-0026/0052).
# Prereq (non-privileged): /srv/ai/scripts/setup-ai-toolkit-mcp.sh
# Then re-run the firewall so mcpo can reach :9002 (ADR-0028):
#   sudo /srv/ai/scripts/setup-firewall.sh
# RUN WITH SUDO:  sudo /srv/ai/scripts/install-ai-toolkit-mcp-service.sh
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo."; exit 1; }

BIN=/srv/ai/venvs/ai-toolkit-mcp/bin/ai-toolkit-mcp
UNIT_SRC=/srv/ai/scripts/ai-toolkit-mcp.service
UNIT=/etc/systemd/system/ai-toolkit-mcp.service

[[ -x $BIN ]]      || { echo "bridge missing at $BIN: run scripts/setup-ai-toolkit-mcp.sh as brad first"; exit 1; }
[[ -f $UNIT_SRC ]] || { echo "unit file missing at $UNIT_SRC"; exit 1; }
[[ -f /srv/ai/ai-toolkit/ui.env ]] || { echo "/srv/ai/ai-toolkit/ui.env (AI_TOOLKIT_AUTH) missing"; exit 1; }

install -m644 "$UNIT_SRC" "$UNIT"
systemctl daemon-reload
systemctl enable ai-toolkit-mcp.service
systemctl restart ai-toolkit-mcp.service

sleep 4
systemctl --no-pager --full status ai-toolkit-mcp.service | head -12
echo
echo "ai-toolkit MCP on :9002/mcp (localhost + mcpo only)."
echo "Next: sudo /srv/ai/scripts/setup-firewall.sh (adds 9002 for mcpo), then"
echo "  /srv/ai/scripts/verify-mcp-lockdown.sh --section aitk"
echo "Logs: journalctl -u ai-toolkit-mcp -f"

#!/usr/bin/env bash
# Build the ai-toolkit MCP bridge: our fork of griptape's ai-toolkit MCP server at a
# pinned commit, in its own venv. Non-privileged (run as brad); re-run after bumping
# AITK_MCP_REF. Then: sudo /srv/ai/scripts/install-ai-toolkit-mcp-service.sh. ADR-0052.
set -euo pipefail
[[ $EUID -ne 0 ]] || { echo "Run as brad, not root."; exit 1; }

REPO_URL=${AITK_MCP_REPO_URL:-https://github.com/bradrlaw/griptape-nodes-library-ai-toolkit-mcp}
REF=${AITK_MCP_REF:-bf95820}   # branch aiserver
SRC=${AITK_MCP_SRC:-/srv/ai/src/ai-toolkit-mcp}
VENV=${AITK_MCP_VENV:-/srv/ai/venvs/ai-toolkit-mcp}
BASE_PY=${AITK_MCP_BASE_PY:-/srv/ai/venvs/hf/bin/python}   # any venv with pip (no python3-venv on the host)

if [[ ! -d $SRC/.git ]]; then
  git clone -q "$REPO_URL" "$SRC"
  git -C "$SRC" remote add upstream https://github.com/griptape-ai/griptape-nodes-library-ai-toolkit-mcp
fi
git -C "$SRC" fetch -q origin
[[ -z $(git -C "$SRC" status --porcelain) ]] || { echo "$SRC has local changes; commit or stash them first."; exit 1; }
git -C "$SRC" checkout -q --detach "$REF"

[[ -x $VENV/bin/python ]] || "$BASE_PY" -m venv --without-pip "$VENV"
"$BASE_PY" -m pip --python "$VENV/bin/python" install -q -e "$SRC" pytest
(cd "$SRC" && "$VENV/bin/python" -m pytest -q)
echo "ai-toolkit-mcp $(git -C "$SRC" rev-parse --short HEAD) ready in $VENV"

#!/usr/bin/env bash
# Installs only the "LiteCa Feature Cache" node of WAS Node Suite as comfyui/custom_nodes/was_liteca, for the `fast`
# option of h3_trailer.py. The full suite (another version may be installed) is left alone. No sudo. Restart ComfyUI after it.
set -euo pipefail
REF=f1bd1a35e1ca125a5337d70d65970ec7b9bdb2f0  # 3.21.0, the version the option was tested with
DEST=${1:-/srv/ai/comfyui/custom_nodes/was_liteca}
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
git init -q "$TMP/was"
git -C "$TMP/was" fetch -q --depth 1 https://github.com/WASasquatch/was-node-suite-comfyui "$REF"
git -C "$TMP/was" checkout -q FETCH_HEAD
FILES="LICENSE nodes/sampling/liteca.py modules/__init__.py modules/config modules/deps.py modules/interface/__init__.py
  modules/interface/channel.py modules/interface/run_result.py modules/log.py modules/model/__init__.py
  modules/model/adaptive_detail.py modules/model/sampling_window.py modules/model/liteca modules/util/__init__.py
  modules/util/file_listing.py modules/util/sandbox.py"
mkdir -p "$TMP/node"
(cd "$TMP/was" && cp --parents -r $FILES "$TMP/node/")
touch "$TMP/node/nodes/__init__.py" "$TMP/node/nodes/sampling/__init__.py"
cat > "$TMP/node/__init__.py" <<'PY'
"""LiteCa Feature Cache from WAS Node Suite (MIT; LiteCa itself Apache-2.0), installed by scripts/install-liteca-node.sh."""
from comfy_api.latest import ComfyExtension

from .nodes.sampling.liteca import LiteCaFeatureCache


class LiteCaExtension(ComfyExtension):
    async def get_node_list(self):
        return [LiteCaFeatureCache]


async def comfy_entrypoint():
    return LiteCaExtension()
PY
rm -rf "$DEST"
mv "$TMP/node" "$DEST"
echo "installed $DEST; restart ComfyUI to load it"

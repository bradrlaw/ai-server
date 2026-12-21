#!/usr/bin/env bash
# Install git hooks that block private names (personal LoRAs, trigger words, datasets, jobs)
# from commits and pushes. See scripts/check-private-terms.py. No sudo needed; re-run after a
# fresh clone. The hooks live in .git/hooks (untracked), so they stay active on every branch.
set -euo pipefail
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
gd=$(git -C "$repo" rev-parse --git-common-dir)
case $gd in /*) ;; *) gd=$repo/$gd ;; esac
checker=$repo/scripts/check-private-terms.py

for hook in pre-commit commit-msg pre-push; do
  case $hook in
    pre-commit) args='--staged' ;;
    commit-msg) args='--msg "$1"' ;;
    pre-push)   args='--push' ;;
  esac
  cat > "$gd/hooks/$hook" <<EOF
#!/bin/sh
# Installed by scripts/install-git-hooks.sh: block private names from GitHub (public repo).
checker="$checker"
if [ ! -f "\$checker" ]; then
  echo "private-terms guard: \$checker missing on this branch; refusing (copy it from main)." >&2
  exit 1
fi
exec python3 "\$checker" $args
EOF
  chmod 755 "$gd/hooks/$hook"
  echo "installed $gd/hooks/$hook"
done

terms=$gd/info/private-terms
if [ ! -s "$terms" ]; then
  mkdir -p "$gd/info"
  printf '# Private names that must never reach GitHub (inside .git, never tracked). One per line.\n' > "$terms"
  chmod 600 "$terms"
  echo "created $terms: add private names to it"
fi
python3 "$checker" --list-sources

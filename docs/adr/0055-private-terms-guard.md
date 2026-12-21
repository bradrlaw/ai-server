# ADR-0055: Block private names from the public repo with local git hooks

- **Status:** Accepted
- **Date:** 2026-12-21
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
This repo is public. Two commits on the fp16-training branch (ADR-0054) named the owner's
personal identity LoRA in an ADR heading. The branch was rewritten and force-pushed on
2026-12-21, but GitHub keeps the replaced commits reachable by SHA (and from the PR's
"force-pushed" timeline entry) until GitHub Support purges them. Agents work fast and write a
lot of docs, so a written rule alone isn't enough.

Private names include LoRA trigger words, ai-toolkit dataset and job names, and the file names
of LoRAs in `comfyui/models/loras/`. Many of these are personal or adult. They can also leak
through PNG metadata (ComfyUI writes the prompt and LoRA names into `tEXt` chunks), file paths,
commit messages and PR/issue text.

## Decision
`scripts/check-private-terms.py` checks text, paths and raw blob bytes against terms collected
from **untracked** sources only, so the list itself can never leak:
- `.git/info/private-terms`: names added by hand (inside `.git`, never committable);
- ai-toolkit: dataset folders, job output folders, and job names, trigger words and dataset
  folders from the UI database (read-only);
- ComfyUI LoRA file names (stems of 6+ characters).

Matching is case-insensitive. Hand-added and ai-toolkit terms also match with separators removed.
Hits are printed masked (first 3 characters and the length). False positives go in
`.git/info/private-terms-allow`. With no terms loaded, the checker fails closed.

`scripts/install-git-hooks.sh` installs `pre-commit` (staged paths and full staged blobs),
`commit-msg` and `pre-push` (every new commit's message, paths and blobs) into `.git/hooks`.
The hooks stay active on every branch and fail closed if the checker is missing.

Agents check PR/issue text with `--text` before `gh pr create` / `gh pr comment`. `--gh` audits
everything already on GitHub; `--all` audits the whole git history.

## Consequences
- Positive: names derived from ai-toolkit and the LoRA folder are covered without anyone
  maintaining a list. New datasets, jobs and LoRAs are protected as soon as they exist.
- Positive: on 2026-12-21, `--all` (570 commits) and `--gh` (127 PR/issue texts) were clean
  after the rewrite.
- Negative: the hooks are per clone. Another clone (e.g. on the Mac) needs the installer and its
  own term file, and its ai-toolkit and LoRA sources are empty there.
- Negative: `git commit --no-verify` and the GitHub web editor bypass the hooks. Agents must
  never use `--no-verify`.
- Negative: GitHub's own push protection can't do this. Custom secret-scanning patterns aren't
  available for a personal account's repo, and they would publish the patterns to GitHub anyway.

## Alternatives considered
- **A tracked denylist**: it would publish the names it protects.
- **A server-side check (GitHub Action)**: it runs after the push, when the name is already public.

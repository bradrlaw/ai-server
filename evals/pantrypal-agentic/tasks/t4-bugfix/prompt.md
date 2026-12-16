Beta testers filed six bug reports against the PantryPal prototype in this repository:
`backlog/PP-101.md` to `backlog/PP-106.md`.

Fix all six in the existing code. Find and fix the root cause of each rather than
working around the symptom, keep the changes focused (do not rewrite the app), and make
sure everything described in `spec.md` still works.

Bookkeeping, as the team does for every change:
- In each bug's file set `status: done` in the frontmatter and add a `## Resolution` section
  that explains the root cause and the fix.
- Add a "Bug fixes" entry listing the six issues to `CHANGELOG.md`.

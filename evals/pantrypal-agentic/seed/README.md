# PantryPal (prototype)

Offline-first pantry tracker. Plain HTML/CSS/JavaScript, no build step.

- `index.html`, `styles.css`, `app.js`: the app. Open `index.html` via any static server,
  e.g. `python3 -m http.server`.
- `spec.md`: the functional spec, including the `data-testid` contract used by the
  automated UI tests. Keep it in sync with the app.
- `brief.md`: the product brief.
- `backlog/`: one Markdown file per issue (YAML frontmatter: id, title, status
  `todo|in-progress|done`, priority, milestone, labels, estimate). When an issue is finished,
  set `status: done` and add a `## Resolution` section.
- `CHANGELOG.md`: one entry per shipped issue, newest first.

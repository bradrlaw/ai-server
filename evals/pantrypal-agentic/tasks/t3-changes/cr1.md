Change request 1 of 3 — backlog issue PP-008 "Edit a pantry item".

Users need to fix typos and update quantities or dates after adding an item. Implement it in
the existing prototype (do not rewrite the app from scratch):

- Each pantry item gets an edit button with `data-testid="edit-item"`.
- Clicking it switches that item into an edit form, inside the same `pantry-item` element,
  with these controls pre-filled with the current values:
  `edit-name` (text), `edit-qty` (number), `edit-category` (select, same seven categories),
  `edit-expiry` (`<input type="date">`), plus `save-edit` and `cancel-edit` buttons.
- Save applies the same validation as adding (name required, quantity a whole number >= 1).
  If invalid, show an element with `data-testid="edit-error"` and keep the form open.
  A valid save updates the item, re-sorts the list and persists it.
- Cancel discards the changes and closes the form.
- Everything in `spec.md` must keep working.

Also do the project bookkeeping, as the team does for every change:
- In `backlog/PP-008.md` set `status: done` in the frontmatter and add a `## Resolution`
  section summarising what was implemented.
- Add an entry for PP-008 to `CHANGELOG.md`.
- Update `spec.md` so it documents the new behaviour and test ids.

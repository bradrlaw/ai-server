Change request 3 of 3 — backlog issue PP-011 "Configurable 'expiring soon' window".

Implement it in the existing prototype:

- Add a settings button with `data-testid="settings-toggle"` that shows and hides a small
  settings panel. The panel starts hidden.
- In the panel, a number input with `data-testid="expiring-days"`: how many days ahead an item
  counts as `expiring` (today + 0..N). Default 3, allowed range 1-14.
- When the value is committed (change event, e.g. on blur or Enter) the item statuses and
  highlights update immediately. Values above 14 become 14, values below 1 become 1, and a
  non-number reverts to the previous value; the input shows the corrected value.
- The setting is saved in `localStorage` and restored on reload.
- Everything that already works must keep working.

Bookkeeping: in `backlog/PP-011.md` set `status: done` and add a `## Resolution` section;
add a PP-011 entry to `CHANGELOG.md`; update `spec.md`.

Product also asked for expiry **notifications** as a follow-up. Do not build it. Instead, file
it as a new backlog issue: a new file `backlog/PP-<next free number>.md` that follows the same
format as the existing issues, with `status: todo`, a `notifications` label, a clear
description and at least three acceptance criteria as `- [ ]` checkboxes. Note in it how the
brief's offline-first and no-backend constraints affect the design.

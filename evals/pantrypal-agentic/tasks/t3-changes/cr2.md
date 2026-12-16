Change request 2 of 3 — backlog issue PP-010 "Export pantry as CSV".

Implement it in the existing prototype:

- Add a button with `data-testid="export-csv"` that downloads a file named `pantry.csv`.
- The file starts with the header row `name,quantity,category,expiry`, then one row per
  pantry item: **all** items regardless of the current search or category filter, in the
  same order as the list. `expiry` is `YYYY-MM-DD` or empty when there is none.
- Follow RFC 4180 quoting: a field containing a comma, a double quote or a line break is
  wrapped in double quotes, and double quotes inside it are doubled.
- It must work offline (generate the file in the browser).
- Everything that already works must keep working.

Bookkeeping: in `backlog/PP-010.md` set `status: done` and add a `## Resolution` section;
add a PP-010 entry to `CHANGELOG.md`; update `spec.md`.

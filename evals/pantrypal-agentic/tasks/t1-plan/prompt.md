You are the product lead for PantryPal. Read `brief.md` in this repository; it is the only
input. Turn it into a plan the two developers can start on Monday. Write these files:

1. `docs/PRD.md`: a product requirements document with these sections (as `##` headings):
   `Problem`, `Users`, `Goals`, `Non-goals`, `Requirements`, `Success metrics`,
   `Risks and open questions`. Under Requirements, give every requirement an id
   (`R1`, `R2`, ...) and a priority (`Must`, `Should` or `Could`). Respect the brief's hard
   constraints and say which of the heard ideas are in or out of the MVP and why.

2. `docs/ROADMAP.md`: the 8 weeks to public beta split into milestones. Use one `##` heading
   per milestone, written as `## M<n>: <name> (weeks <a>-<b>)`, then a short goal and the
   issue ids planned for it. Add a final `## Later` section for post-beta work.

3. `backlog/`: one Markdown file per issue, named `PP-001.md`, `PP-002.md`, ... Each file
   starts with YAML frontmatter containing exactly these keys:
   `id` (same as the file name), `title`, `status` (`todo`), `priority` (`P0`, `P1` or `P2`),
   `milestone` (the milestone name from the roadmap, e.g. `M1`, or `Later`),
   `labels` (a YAML list), `estimate` (story points: 1, 2, 3, 5, 8 or 13),
   and `requirements` (a YAML list of PRD ids it delivers, e.g. `[R1, R3]`;
   it may be `[]` only for `Later` ideas that are not PRD requirements).
   The body has a `## Description` and a `## Acceptance criteria` section with `- [ ]`
   checkboxes (at least two, testable). Cover every Must requirement with at least one issue.
   Size the M1..Mn milestones so two developers can realistically finish them in 8 weeks.

Do not write any application code.

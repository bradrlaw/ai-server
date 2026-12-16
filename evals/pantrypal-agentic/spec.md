# PantryPal prototype: functional spec (v1)

Build the PantryPal MVP prototype as a static web app: `index.html` plus any CSS/JS files
next to it, served as-is from the project root. Use plain HTML/CSS/JavaScript only, with
no frameworks, no build step and no network requests (no CDNs or web fonts).

Automated tests drive the UI through the `data-testid` attributes below, so **every listed
test id is required exactly as written**. You may add any other markup, ids, classes or
features you like.

## Page
- The document `<title>` contains `PantryPal`.
- No JavaScript errors in the console during normal use.
- At a 375 px wide viewport the page has no horizontal scrolling.

## Add an item (pantry form)
| test id | element |
|---|---|
| `item-name` | text input: item name |
| `item-qty` | number input: quantity (whole number, default 1) |
| `item-category` | `<select>` with exactly these option values: `Produce`, `Dairy`, `Meat`, `Grains`, `Canned`, `Snacks`, `Other` (default `Other`) |
| `item-expiry` | `<input type="date">`: expiry date (optional) |
| `add-item` | button that adds the item (pressing Enter in the form also adds it) |
| `form-error` | error message element, visible only after an invalid add attempt |

- Name is required (ignore surrounding whitespace). Quantity must be a whole number >= 1.
  An invalid add shows `form-error` and adds nothing. A valid add hides `form-error`.
- After a valid add the name field is cleared.

## Pantry list
| test id | element |
|---|---|
| `pantry-list` | container of the items |
| `pantry-item` | one per item, with attribute `data-name` = the item name, and `data-status` (below) |
| `item-name-label` | inside an item: shows the name |
| `item-qty-label` | inside an item: shows the quantity as a plain number, e.g. `3` |
| `item-category-label` | inside an item: shows the category |
| `item-expiry-label` | inside an item: shows the expiry date in `YYYY-MM-DD` form, or is empty/absent if none |
| `use-item` | inside an item: "use one" button |
| `delete-item` | inside an item: delete button |
| `pantry-count` | text whose only number is how many items are currently shown, e.g. `3 items` |
| `empty-state` | message visible only when the pantry has no items at all |

- Items are sorted by expiry date, soonest first. Items without an expiry date come last.
  Ties keep insertion order.
- `data-status` on each `pantry-item`, using the user's local calendar date:
  - `expired`: expiry date is before today
  - `expiring`: expiry date is today or within the next 3 days (today + 0..3)
  - `ok`: later than that
  - `none`: no expiry date
- Expired and expiring items must also be visually highlighted (not just the attribute).
- **Use one:** decreases the quantity by 1. When it reaches 0 the item is removed from the
  pantry and its name is added to the shopping list, unless an unchecked shopping item with
  the same name (case-insensitive) is already there.
- **Delete:** removes the item; it is not added to the shopping list.

## Search and filter
| test id | element |
|---|---|
| `search` | text input: shows only items whose name contains the text (case-insensitive) |
| `category-filter` | `<select>` with option value `All` (default) plus the seven categories |

Search and category filter combine (both must match). `pantry-count` reflects the items shown.

## Shopping list
| test id | element |
|---|---|
| `shopping-input` | text input for a manual shopping item |
| `add-shopping` | button that adds it (Enter in the input also adds it); blank input adds nothing |
| `shopping-list` | container |
| `shopping-item` | one per entry, attribute `data-name` = the name |
| `shopping-check` | inside an entry: checkbox marking it as bought |
| `clear-checked` | button that removes all checked entries |

## Persistence
Pantry items and the shopping list (including checked state) are saved in `localStorage`
and restored on reload.

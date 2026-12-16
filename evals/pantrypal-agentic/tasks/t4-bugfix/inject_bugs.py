#!/usr/bin/env python3
"""Inject the six T4 bugs into a copy of reference/app.js (in place). Fails loudly if the
reference changed so a replacement no longer applies."""
import sys
p = sys.argv[1]
s = open(p).read()
R = [
    # PP-101: compares against "now" instead of today's date -> today = expired, +4 = expiring
    ('''    const [ty, tm, td] = todayISO().split("-").map(Number);
    return Math.round((Date.UTC(y, m - 1, d) - Date.UTC(ty, tm - 1, td)) / 864e5);''',
     '''    return Math.floor((Date.UTC(y, m - 1, d) - Date.now()) / 864e5);'''),
    # PP-102: search compares the raw name with the lower-cased query
    ('(!q || i.name.toLowerCase().includes(q))', '(!q || i.name.includes(q))'),
    # PP-103: no duplicate check when a used-up item goes to the shopping list
    ('''    if (state.shopping.some((s) => !s.checked && s.name.toLowerCase() === n.toLowerCase())) return;
''', ''),
    # PP-104: ticking a shopping item is never saved
    ('on: { change: (e) => { s.checked = e.target.checked; save(); render(); } }',
     'on: { change: (e) => { s.checked = e.target.checked; render(); } }'),
    # PP-105: "Use one" acts on the item at the same index of the unsorted, unfiltered state
    ('list.replaceChildren(...shown.map((i) => el("li",', 'list.replaceChildren(...shown.map((i, idx) => el("li",'),
    ('on: { click: () => useOne(i.id) } }', 'on: { click: () => useOne(state.items[idx].id) } }'),
    # PP-106: "today" is the UTC date, not the user's local date (bites once PP-101 is fixed by
    # going back to todayISO(), and west/east of UTC)
    ('    const d = new Date();\n'
     '    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;',
     '    return new Date().toISOString().slice(0, 10);'),
]
for a, b in R:
    assert s.count(a) == 1, f"bug injection anchor not found: {a[:60]!r}"
    s = s.replace(a, b)
open(p, "w").write(s)

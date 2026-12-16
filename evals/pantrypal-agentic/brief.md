# Product brief: PantryPal

_Fictional product used by the agentic A/B eval. Frozen: changing it invalidates prior runs._

## The problem
Households throw away food because nobody remembers what is in the cupboard or when it
expires. Shopping lists live on scraps of paper, so the same items get bought twice while the
ones that actually ran out are forgotten.

## Who it is for
- **Busy parents** (primary) who do one big weekly shop and want to see what expires soon.
- **Students in shared flats** who want a cheap, simple list on their phone.
- **Older adults** who need large, readable controls and no sign-up.

## Product idea
PantryPal is a small web app that tracks pantry items (name, quantity, category, expiry
date), highlights what is about to expire, and turns used-up items into a shopping list.

## Hard constraints (must hold for the MVP)
1. **Offline-first:** it must work with no network after the first load. Data stays on the
   device (browser storage). No backend in the MVP.
2. **No accounts or sign-up** in the MVP.
3. **Mobile-first:** usable one-handed on a 375 px wide phone screen.
4. **Accessible:** WCAG 2.1 AA (labels, contrast, keyboard use).
5. **Static hosting only:** plain HTML/CSS/JavaScript, no build step, no frameworks or CDNs.

## Team and timeline
- Two developers (one front-end, one full-stack) and a part-time designer.
- 8 weeks to a public beta. Work is tracked as GitHub-style issues in `backlog/`.

## Ideas we have heard (not all belong in the MVP)
- Barcode scanning to add items.
- Expiry reminders / notifications.
- Sharing one pantry between household members (needs sync, so a backend).
- Recipe suggestions from items that expire soon.
- Export the pantry as CSV.
- Editing an item after it has been added.
- A configurable "expiring soon" window (default 3 days).
- Categories (Produce, Dairy, Meat, Grains, Canned, Snacks, Other) and search.

## Success looks like
- A new user adds their first 10 items in under 3 minutes.
- Weekly active households keep using it for 4+ weeks.
- Users report throwing away less food (in-app one-question survey later).

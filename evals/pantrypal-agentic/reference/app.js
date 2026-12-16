"use strict";
(() => {
  const KEY = "pantrypal.v1";
  const $ = (id) => document.getElementById(id);
  const state = load();

  function load() {
    try {
      const s = JSON.parse(localStorage.getItem(KEY));
      if (s && Array.isArray(s.items) && Array.isArray(s.shopping)) return s;
    } catch (e) { /* corrupt storage: start fresh */ }
    return { items: [], shopping: [], seq: 1 };
  }
  const save = () => localStorage.setItem(KEY, JSON.stringify(state));

  function todayISO() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }
  function daysUntil(iso) {
    const [y, m, d] = iso.split("-").map(Number);
    const [ty, tm, td] = todayISO().split("-").map(Number);
    return Math.round((Date.UTC(y, m - 1, d) - Date.UTC(ty, tm - 1, td)) / 864e5);
  }
  function status(item) {
    if (!item.expiry) return "none";
    const n = daysUntil(item.expiry);
    if (n < 0) return "expired";
    return n <= 3 ? "expiring" : "ok";
  }
  function sorted(items) {
    return [...items].sort((a, b) => {
      if (!a.expiry !== !b.expiry) return a.expiry ? -1 : 1;
      if (a.expiry && a.expiry !== b.expiry) return a.expiry < b.expiry ? -1 : 1;
      return a.id - b.id;
    });
  }

  function el(tag, props = {}, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (k === "testid") e.dataset.testid = v;
      else if (k === "dataset") Object.assign(e.dataset, v);
      else if (k === "on") for (const [ev, fn] of Object.entries(v)) e.addEventListener(ev, fn);
      else e[k] = v;
    }
    e.append(...kids);
    return e;
  }

  function addToShopping(name) {
    const n = name.trim();
    if (!n) return;
    if (state.shopping.some((s) => !s.checked && s.name.toLowerCase() === n.toLowerCase())) return;
    state.shopping.push({ name: n, checked: false });
  }

  function render() {
    const q = $("search").value.trim().toLowerCase();
    const cat = $("category-filter").value;
    const shown = sorted(state.items).filter((i) =>
      (!q || i.name.toLowerCase().includes(q)) && (cat === "All" || i.category === cat));
    const list = $("pantry-list");
    list.replaceChildren(...shown.map((i) => el("li",
      { className: "item", testid: "pantry-item", dataset: { name: i.name, status: status(i) } },
      el("span", { className: "name", testid: "item-name-label", textContent: i.name }),
      el("span", { className: "meta" }, "Qty ", el("span", { testid: "item-qty-label", textContent: String(i.qty) })),
      el("span", { className: "meta", testid: "item-category-label", textContent: i.category }),
      el("span", { className: "meta" }, i.expiry ? "Expires " : "",
        el("time", { testid: "item-expiry-label", textContent: i.expiry || "", dateTime: i.expiry || "" })),
      el("span", { className: "badge" }),
      el("button", { type: "button", testid: "use-item", textContent: "Use one",
        ariaLabel: `Use one ${i.name}`, on: { click: () => useOne(i.id) } }),
      el("button", { type: "button", testid: "delete-item", textContent: "Delete",
        ariaLabel: `Delete ${i.name}`, on: { click: () => remove(i.id) } }))));
    $("pantry-count").textContent = `${shown.length} ${shown.length === 1 ? "item" : "items"}`;
    $("empty-state").hidden = state.items.length > 0;

    $("shopping-list").replaceChildren(...state.shopping.map((s, idx) => el("li",
      { className: "shop" + (s.checked ? " done" : ""), testid: "shopping-item", dataset: { name: s.name } },
      el("input", { type: "checkbox", testid: "shopping-check", checked: s.checked, ariaLabel: `Bought ${s.name}`,
        on: { change: (e) => { s.checked = e.target.checked; save(); render(); } } }),
      el("span", { textContent: s.name }))));
  }

  function useOne(id) {
    const i = state.items.find((x) => x.id === id);
    if (!i) return;
    i.qty -= 1;
    if (i.qty <= 0) {
      state.items = state.items.filter((x) => x.id !== id);
      addToShopping(i.name);
    }
    save(); render();
  }
  function remove(id) {
    state.items = state.items.filter((x) => x.id !== id);
    save(); render();
  }

  $("add-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const name = $("item-name").value.trim();
    const raw = $("item-qty").value.trim();
    const qty = Number(raw);
    const err = $("form-error");
    let msg = "";
    if (!name) msg = "Please enter a name.";
    else if (!/^\d+$/.test(raw) || qty < 1) msg = "Quantity must be a whole number of at least 1.";
    if (msg) { err.textContent = msg; err.hidden = false; return; }
    err.hidden = true;
    state.items.push({ id: state.seq++, name, qty, category: $("item-category").value, expiry: $("item-expiry").value || "" });
    $("item-name").value = "";
    save(); render();
    $("item-name").focus();
  });
  $("shop-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const v = $("shopping-input").value.trim();
    if (!v) return;
    state.shopping.push({ name: v, checked: false });
    $("shopping-input").value = "";
    save(); render();
  });
  $("clear-checked").addEventListener("click", () => {
    state.shopping = state.shopping.filter((s) => !s.checked);
    save(); render();
  });
  $("search").addEventListener("input", render);
  $("category-filter").addEventListener("change", render);
  render();
})();

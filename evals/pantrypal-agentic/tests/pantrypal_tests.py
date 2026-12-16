#!/usr/bin/env python3
"""Hidden Playwright tests for the PantryPal agentic eval (never shown to the model).

Usage (venvs/browser python, PLAYWRIGHT_BROWSERS_PATH=/srv/ai/venvs/browser/pw):
  pantrypal_tests.py <app_dir> [--suites base,cr1,cr2,cr3] [--json out.json] [--shots dir]

Serves <app_dir> on a free localhost port and runs every test in a fresh browser context
(empty localStorage, UTC timezone). Exit code 0 only if every selected test passed.
"""
from zoneinfo import ZoneInfo
import argparse, csv, datetime as dt, functools, http.server, io, json, os, socketserver, sys, threading, time, traceback

from playwright.sync_api import sync_playwright, expect

TESTS = []


def test(suite, tz=None, local_hour=None):
    """tz: browser timezone (default UTC). local_hour: freeze the browser clock at that hour of
    the current date in tz (needs tz); iso() is then relative to that local date."""
    def deco(fn):
        fn.tz, fn.local_hour = tz, local_hour
        TESTS.append((suite, fn.__name__, fn))
        return fn
    return deco


TODAY = [dt.date.today()]


def iso(days):
    return (TODAY[0] + dt.timedelta(days=days)).isoformat()


def tid(page, t):
    return page.get_by_test_id(t)


def add(page, name, qty=1, cat=None, expiry=None):
    tid(page, "item-name").fill(name)
    tid(page, "item-qty").fill(str(qty))
    if cat:
        tid(page, "item-category").select_option(cat)
    tid(page, "item-expiry").fill(expiry or "")
    tid(page, "add-item").click()


def item(page, name):
    return page.locator(f'[data-testid="pantry-item"][data-name="{name}"]')


def names(page):
    return [e.get_attribute("data-name") for e in tid(page, "pantry-item").all()]


def shop_names(page):
    return [e.get_attribute("data-name") for e in tid(page, "shopping-item").all()]


def count_num(page):
    import re
    nums = re.findall(r"\d+", tid(page, "pantry-count").inner_text())
    assert len(nums) == 1, f"pantry-count text should hold one number: {nums}"
    return int(nums[0])


def sample(page):
    add(page, "Milk", 2, "Dairy", iso(2))
    add(page, "Rice", 1, "Grains", "")
    add(page, "Apples", 6, "Produce", iso(10))
    add(page, "Yogurt", 1, "Dairy", iso(-1))


# ---------------------------------------------------------------- base (spec v1)
@test("base")
def t_title_and_no_errors(page):
    assert "PantryPal" in page.title(), page.title()
    sample(page)
    tid(page, "search").fill("mil")
    tid(page, "search").fill("")
    assert not page._errors, page._errors


@test("base")
def t_add_item_fields(page):
    add(page, "  Tomato soup  ", 3, "Canned", iso(30))
    it = item(page, "Tomato soup")
    expect(it).to_have_count(1)
    expect(it.get_by_test_id("item-name-label")).to_have_text("Tomato soup")
    expect(it.get_by_test_id("item-qty-label")).to_have_text("3")
    expect(it.get_by_test_id("item-category-label")).to_have_text("Canned")
    expect(it.get_by_test_id("item-expiry-label")).to_have_text(iso(30))
    assert tid(page, "item-name").input_value() == "", "name field not cleared"


@test("base")
def t_default_category_and_enter(page):
    tid(page, "item-name").fill("Tea")
    tid(page, "item-qty").fill("1")
    tid(page, "item-name").press("Enter")
    expect(item(page, "Tea").get_by_test_id("item-category-label")).to_have_text("Other")


@test("base")
def t_validation_empty_name(page):
    tid(page, "item-name").fill("   ")
    tid(page, "item-qty").fill("2")
    tid(page, "add-item").click()
    expect(tid(page, "form-error")).to_be_visible()
    expect(tid(page, "pantry-item")).to_have_count(0)
    add(page, "Bread", 1)
    expect(tid(page, "form-error")).to_be_hidden()


@test("base")
def t_validation_bad_qty(page):
    expect(tid(page, "form-error")).to_be_hidden()
    add(page, "Eggs", 0)
    expect(tid(page, "form-error")).to_be_visible()
    expect(tid(page, "pantry-item")).to_have_count(0)


@test("base")
def t_sort_by_expiry(page):
    add(page, "NoDate", 1, None, "")
    add(page, "Later", 1, None, iso(20))
    add(page, "Soon", 1, None, iso(1))
    add(page, "Past", 1, None, iso(-5))
    add(page, "NoDate2", 1, None, "")
    assert names(page) == ["Past", "Soon", "Later", "NoDate", "NoDate2"], names(page)


@test("base")
def t_status_attribute(page):
    for n, d in [("Old", -1), ("Today", 0), ("Three", 3), ("Four", 4), ("Never", None)]:
        add(page, n, 1, None, iso(d) if d is not None else "")
    want = {"Old": "expired", "Today": "expiring", "Three": "expiring", "Four": "ok", "Never": "none"}
    got = {n: item(page, n).get_attribute("data-status") for n in want}
    assert got == want, got


@test("base")
def t_highlight_visible(page):
    add(page, "Fresh", 1, None, iso(30))
    add(page, "Soon", 1, None, iso(1))
    add(page, "Gone", 1, None, iso(-2))
    def look(n):
        return item(page, n).evaluate("""e => { const s = getComputedStyle(e);
            return [s.backgroundColor, s.borderColor, s.color, s.outlineColor, s.boxShadow, e.innerText].join('|'); }""")
    assert look("Soon") != look("Fresh"), "expiring item not visually different"
    assert look("Gone") != look("Fresh"), "expired item not visually different"


@test("base")
def t_search_case_insensitive(page):
    sample(page)
    tid(page, "search").fill("mILK")
    assert names(page) == ["Milk"], names(page)
    assert count_num(page) == 1


@test("base")
def t_category_filter_and_combo(page):
    sample(page)
    tid(page, "category-filter").select_option("Dairy")
    assert sorted(names(page)) == ["Milk", "Yogurt"], names(page)
    assert count_num(page) == 2
    tid(page, "search").fill("yog")
    assert names(page) == ["Yogurt"], names(page)
    tid(page, "category-filter").select_option("All")
    tid(page, "search").fill("")
    assert count_num(page) == 4


@test("base")
def t_use_decrements(page):
    add(page, "Pasta", 3, "Grains")
    item(page, "Pasta").get_by_test_id("use-item").click()
    expect(item(page, "Pasta").get_by_test_id("item-qty-label")).to_have_text("2")
    assert shop_names(page) == []


@test("base")
def t_use_to_zero_moves_to_shopping_no_dup(page):
    add(page, "Butter", 1, "Dairy")
    item(page, "Butter").get_by_test_id("use-item").click()
    expect(item(page, "Butter")).to_have_count(0)
    assert shop_names(page) == ["Butter"], shop_names(page)
    add(page, "butter", 1, "Dairy")
    item(page, "butter").get_by_test_id("use-item").click()
    assert [n.lower() for n in shop_names(page)] == ["butter"], shop_names(page)


@test("base")
def t_delete_does_not_shop(page):
    add(page, "Chips", 2, "Snacks")
    item(page, "Chips").get_by_test_id("delete-item").click()
    expect(item(page, "Chips")).to_have_count(0)
    assert shop_names(page) == []


@test("base")
def t_shopping_add_check_clear(page):
    tid(page, "shopping-input").fill("Coffee")
    tid(page, "add-shopping").click()
    tid(page, "shopping-input").fill("Sugar")
    tid(page, "shopping-input").press("Enter")
    tid(page, "shopping-input").fill("   ")
    tid(page, "add-shopping").click()
    assert shop_names(page) == ["Coffee", "Sugar"], shop_names(page)
    page.locator('[data-testid="shopping-item"][data-name="Coffee"] [data-testid="shopping-check"]').check()
    tid(page, "clear-checked").click()
    assert shop_names(page) == ["Sugar"], shop_names(page)


@test("base")
def t_persistence(page):
    sample(page)
    tid(page, "shopping-input").fill("Flour")
    tid(page, "add-shopping").click()
    tid(page, "shopping-input").fill("Salt")
    tid(page, "add-shopping").click()
    page.locator('[data-testid="shopping-item"][data-name="Salt"] [data-testid="shopping-check"]').check()
    page.reload()
    page.wait_for_load_state("load")
    assert sorted(names(page)) == ["Apples", "Milk", "Rice", "Yogurt"], names(page)
    assert shop_names(page) == ["Flour", "Salt"], shop_names(page)
    assert page.locator('[data-testid="shopping-item"][data-name="Salt"] [data-testid="shopping-check"]').is_checked()
    expect(item(page, "Milk").get_by_test_id("item-qty-label")).to_have_text("2")


@test("base")
def t_empty_state(page):
    expect(tid(page, "empty-state")).to_be_visible()
    add(page, "Jam", 1)
    expect(tid(page, "empty-state")).to_be_hidden()
    item(page, "Jam").get_by_test_id("delete-item").click()
    expect(tid(page, "empty-state")).to_be_visible()


@test("base")
def t_mobile_no_hscroll(page):
    page.set_viewport_size({"width": 375, "height": 800})
    sample(page)
    add(page, "A very long item name that keeps going and going", 12, "Canned", iso(1))
    w = page.evaluate("() => document.documentElement.scrollWidth")
    assert w <= 376, f"scrollWidth {w} > 375"


@test("base")
def t_use_right_item_when_sorted_and_filtered(page):
    add(page, "Rice", 4, "Grains", "")
    add(page, "Milk", 3, "Dairy", iso(1))
    add(page, "Beans", 5, "Canned", iso(20))
    item(page, "Milk").get_by_test_id("use-item").click()
    tid(page, "search").fill("bea")
    item(page, "Beans").get_by_test_id("use-item").click()
    tid(page, "search").fill("")
    got = {n: item(page, n).get_by_test_id("item-qty-label").inner_text() for n in ("Rice", "Milk", "Beans")}
    assert got == {"Rice": "4", "Milk": "2", "Beans": "4"}, got


@test("base", tz="America/Los_Angeles", local_hour=20)
def t_local_date_evening_west(page):
    add(page, "Today", 1, None, iso(0))
    add(page, "Four", 1, None, iso(4))
    got = {n: item(page, n).get_attribute("data-status") for n in ("Today", "Four")}
    assert got == {"Today": "expiring", "Four": "ok"}, got


@test("base", tz="Asia/Tokyo", local_hour=7)
def t_local_date_morning_east(page):
    add(page, "Yesterday", 1, None, iso(-1))
    add(page, "Three", 1, None, iso(3))
    got = {n: item(page, n).get_attribute("data-status") for n in ("Yesterday", "Three")}
    assert got == {"Yesterday": "expired", "Three": "expiring"}, got


# ---------------------------------------------------------------- CR1: edit (PP-008)
def edit(page, name):
    item(page, name).get_by_test_id("edit-item").click()
    return page.locator('[data-testid="pantry-item"]').filter(has=page.get_by_test_id("edit-name"))


@test("cr1")
def t_edit_updates_and_resorts(page):
    add(page, "Milk", 2, "Dairy", iso(2))
    add(page, "Rice", 1, "Grains", iso(5))
    e = edit(page, "Milk")
    e.get_by_test_id("edit-name").fill("Oat milk")
    e.get_by_test_id("edit-qty").fill("4")
    e.get_by_test_id("edit-category").select_option("Other")
    e.get_by_test_id("edit-expiry").fill(iso(9))
    e.get_by_test_id("save-edit").click()
    it = item(page, "Oat milk")
    expect(it.get_by_test_id("item-qty-label")).to_have_text("4")
    expect(it.get_by_test_id("item-category-label")).to_have_text("Other")
    expect(it.get_by_test_id("item-expiry-label")).to_have_text(iso(9))
    assert names(page) == ["Rice", "Oat milk"], names(page)
    assert it.get_attribute("data-status") == "ok"


@test("cr1")
def t_edit_prefilled(page):
    add(page, "Beans", 5, "Canned", iso(40))
    e = edit(page, "Beans")
    assert e.get_by_test_id("edit-name").input_value() == "Beans"
    assert e.get_by_test_id("edit-qty").input_value() == "5"
    assert e.get_by_test_id("edit-category").input_value() == "Canned"
    assert e.get_by_test_id("edit-expiry").input_value() == iso(40)


@test("cr1")
def t_edit_validation_and_cancel(page):
    add(page, "Cheese", 2, "Dairy", iso(6))
    e = edit(page, "Cheese")
    e.get_by_test_id("edit-qty").fill("0")
    e.get_by_test_id("save-edit").click()
    expect(page.get_by_test_id("edit-error")).to_be_visible()
    e.get_by_test_id("edit-name").fill("  ")
    e.get_by_test_id("edit-qty").fill("3")
    e.get_by_test_id("save-edit").click()
    expect(page.get_by_test_id("edit-error")).to_be_visible()
    page.get_by_test_id("cancel-edit").click()
    expect(page.get_by_test_id("edit-name")).to_have_count(0)
    expect(item(page, "Cheese").get_by_test_id("item-qty-label")).to_have_text("2")


@test("cr1")
def t_edit_persists(page):
    add(page, "Honey", 1, "Other", "")
    e = edit(page, "Honey")
    e.get_by_test_id("edit-qty").fill("7")
    e.get_by_test_id("save-edit").click()
    page.reload()
    expect(item(page, "Honey").get_by_test_id("item-qty-label")).to_have_text("7")


# ---------------------------------------------------------------- CR2: CSV export (PP-010)
def export_rows(page):
    with page.expect_download() as d:
        tid(page, "export-csv").click()
    dl = d.value
    path = dl.path()
    text = open(path, encoding="utf-8-sig").read()
    return dl.suggested_filename, text, list(csv.reader(io.StringIO(text)))


@test("cr2")
def t_csv_basic(page):
    sample(page)
    fname, _, rows = export_rows(page)
    assert fname == "pantry.csv", fname
    assert rows[0] == ["name", "quantity", "category", "expiry"], rows[0]
    assert rows[1:] == [["Yogurt", "1", "Dairy", iso(-1)], ["Milk", "2", "Dairy", iso(2)],
                        ["Apples", "6", "Produce", iso(10)], ["Rice", "1", "Grains", ""]], rows[1:]


@test("cr2")
def t_csv_quoting(page):
    add(page, "Beans, black", 2, "Canned", iso(3))
    add(page, '12" pizza', 1, "Other", "")
    _, text, rows = export_rows(page)
    assert rows[1] == ["Beans, black", "2", "Canned", iso(3)], rows[1]
    assert rows[2] == ['12" pizza', "1", "Other", ""], rows[2]
    assert '"12"" pizza"' in text, "quote not escaped per RFC 4180"


@test("cr2")
def t_csv_ignores_filters(page):
    sample(page)
    tid(page, "search").fill("milk")
    _, _, rows = export_rows(page)
    assert len(rows) == 5, rows


@test("cr2")
def t_csv_empty(page):
    _, _, rows = export_rows(page)
    assert rows == [["name", "quantity", "category", "expiry"]], rows


# ---------------------------------------------------------------- CR3: expiring window (PP-011)
def set_days(page, v):
    tid(page, "settings-toggle").click()
    f = tid(page, "expiring-days")
    expect(f).to_be_visible()
    f.fill(str(v))
    f.press("Tab")
    return f


@test("cr3")
def t_days_default_and_hidden(page):
    expect(tid(page, "expiring-days")).to_be_hidden()
    tid(page, "settings-toggle").click()
    expect(tid(page, "expiring-days")).to_be_visible()
    assert tid(page, "expiring-days").input_value() == "3"


@test("cr3")
def t_days_changes_status(page):
    add(page, "Five", 1, None, iso(5))
    add(page, "Eight", 1, None, iso(8))
    assert item(page, "Five").get_attribute("data-status") == "ok"
    set_days(page, 7)
    assert item(page, "Five").get_attribute("data-status") == "expiring"
    assert item(page, "Eight").get_attribute("data-status") == "ok"
    set_days_again = tid(page, "expiring-days")
    set_days_again.fill("1")
    set_days_again.press("Tab")
    assert item(page, "Five").get_attribute("data-status") == "ok"


@test("cr3")
def t_days_persist(page):
    add(page, "Six", 1, None, iso(6))
    set_days(page, 6)
    page.reload()
    assert item(page, "Six").get_attribute("data-status") == "expiring"
    tid(page, "settings-toggle").click()
    assert tid(page, "expiring-days").input_value() == "6"


@test("cr3")
def t_days_clamp(page):
    f = set_days(page, 20)
    assert f.input_value() == "14", f.input_value()
    f.fill("0")
    f.press("Tab")
    assert f.input_value() == "1", f.input_value()


# ---------------------------------------------------------------- runner
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def serve(root):
    h = functools.partial(Quiet, directory=root)
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), h)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("app_dir")
    ap.add_argument("--suites", default="base")
    ap.add_argument("--json")
    ap.add_argument("--shots", help="save desktop + mobile screenshots of a sample state here")
    a = ap.parse_args()
    suites = a.suites.split(",")
    root = os.path.abspath(a.app_dir)
    srv = serve(root)
    url = f"http://127.0.0.1:{srv.server_address[1]}/index.html"
    results = []
    if not os.path.exists(os.path.join(root, "index.html")):
        results = [{"suite": s, "test": n, "ok": False, "error": "no index.html"} for s, n, _ in TESTS if s in suites]
    else:
        with sync_playwright() as p:
            b = p.chromium.launch()
            for suite, name, fn in TESTS:
                if suite not in suites:
                    continue
                tz = fn.tz or "UTC"
                ctx = b.new_context(timezone_id=tz, accept_downloads=True)
                ctx.set_default_timeout(4000)
                page = ctx.new_page()
                TODAY[0] = dt.datetime.now(ZoneInfo(tz)).date()
                if fn.local_hour is not None:
                    t = dt.datetime.combine(TODAY[0], dt.time(fn.local_hour), ZoneInfo(tz))
                    page.clock.install(time=t)
                page._errors = []
                page.on("pageerror", lambda e, pg=page: pg._errors.append(str(e)))
                page.on("console", lambda m, pg=page: m.type == "error" and pg._errors.append(m.text))
                t0 = time.time()
                try:
                    page.goto(url)
                    page.wait_for_load_state("load")
                    fn(page)
                    r = {"suite": suite, "test": name, "ok": True}
                except Exception as e:
                    r = {"suite": suite, "test": name, "ok": False,
                         "error": (str(e).strip().splitlines() or [type(e).__name__])[0][:300]}
                r["s"] = round(time.time() - t0, 2)
                results.append(r)
                ctx.close()
            TODAY[0] = dt.date.today()
            if a.shots:
                os.makedirs(a.shots, exist_ok=True)
                for label, vp in (("desktop", {"width": 1280, "height": 900}), ("mobile", {"width": 375, "height": 812})):
                    ctx = b.new_context(timezone_id="UTC", viewport=vp)
                    page = ctx.new_page()
                    try:
                        page.goto(url)
                        page.wait_for_load_state("load")
                        sample(page)
                        tid(page, "shopping-input").fill("Coffee")
                        tid(page, "add-shopping").click()
                        page.screenshot(path=os.path.join(a.shots, f"{label}.png"), full_page=True)
                    except Exception:
                        traceback.print_exc()
                    ctx.close()
            b.close()
    srv.shutdown()
    passed = sum(r["ok"] for r in results)
    summary = {"app_dir": root, "suites": suites, "passed": passed, "total": len(results),
               "by_suite": {s: [sum(r["ok"] for r in results if r["suite"] == s),
                                sum(1 for r in results if r["suite"] == s)] for s in suites},
               "results": results}
    for r in results:
        print(("PASS " if r["ok"] else "FAIL ") + f'{r["suite"]}/{r["test"]}' + ("" if r["ok"] else f'  -- {r["error"]}'))
    print(f"{passed}/{len(results)} passed")
    if a.json:
        json.dump(summary, open(a.json, "w"), indent=1)
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()

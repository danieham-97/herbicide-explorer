"""End-to-end browser test. Usage: python tests/e2e.py [base_url]"""
import re
import sys
from playwright.sync_api import sync_playwright

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/"
errors, results = [], []

def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))

with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 1280, "height": 900})
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
    pg.goto(base); pg.wait_for_selector(".hero")

    check("sample banner shown", "Sample data" in pg.inner_text("#banner"))
    # --- start page
    check("start page shows hero, steps and HRAC tiles (no product list yet)", pg.locator(".hero").count() == 1 and pg.locator(".steps").count() == 1 and pg.locator(".tile").count() >= 5 and pg.locator(".card").count() == 0)
    check("start page stats show active product count", "5" in pg.inner_text(".stats") and "active products" in pg.inner_text(".stats"))
    pg.click('[data-a="bymoa"][data-v="4"]')
    check("HRAC tile opens results filtered to that group", pg.locator(".card").count() == 1 and "moa=4" in pg.evaluate("location.hash"))
    check("active filter chip shown and removable", pg.locator("#chipsrow .chipbtn", has_text="Group 4").count() == 1)
    pg.click('#chipsrow [data-a="clearf"]')
    check("removing last filter returns to start page", pg.locator(".hero .stats").count() == 1 and pg.locator(".card").count() == 0)
    pg.click('[data-a="browse"]')
    check("Browse all = 5 active cards", pg.locator(".card").count() == 5, pg.locator(".card").count())
    pg.select_option('[data-f="status"]', "")
    check("All status = 6 cards", pg.locator(".card").count() == 6)
    pg.fill("#q", "atrazine")
    check("search by ingredient", pg.locator(".card").count() == 1 and "Triple" in pg.inner_text("#results"))
    check("count line updated", "1 product" in pg.inner_text("#count"), pg.inner_text("#count"))
    pg.fill("#q", "sample brand glyphosate")
    check("brand name search (alt names)", pg.locator(".card").count() == 1, pg.locator(".card").count())
    check("card shows 'Also sold as' brand names", "Also sold as" in pg.inner_text("#results") and "Sample Brand Glyphosate Pro" in pg.inner_text("#results"))
    pg.fill("#q", "")
    pg.select_option('[data-f="moa"]', "4")
    check("filter HRAC 4 (auxin)", pg.locator(".card").count() == 1)
    pg.select_option('[data-f="moa"]', "")
    pg.click("details.more summary")
    pg.select_option('[data-f="rup"]', "true")
    check("RUP filter", pg.locator(".card").count() == 1)
    check("More filters opens itself when one is active", pg.locator("details.more[open]").count() == 1)
    pg.select_option('[data-f="rup"]', "")
    pg.click('[data-a="reset"]')
    check("Start over returns to start page", pg.locator(".hero .stats").count() == 1 and pg.locator("#q").input_value() == "")
    pg.click('[data-a="search"][data-v="glyphosate"]') if pg.locator('[data-a="search"][data-v="glyphosate"]').count() else None
    pg.fill("#q", "gly")
    check("typing on the start page switches to results and keeps focus", pg.locator(".card").count() >= 1 and pg.evaluate("document.activeElement.id") == "q")
    pg.type("#q", "pho")
    check("typing continues without losing characters", pg.input_value("#q") == "glypho", pg.input_value("#q"))
    pg.fill("#q", "")
    check("emptying the search returns to start page", pg.locator(".hero .stats").count() == 1)
    pg.click('[data-a="browse"]')

    pg.fill("#q", "xss<img src=x onerror=window.__x=1>")
    check("no results message + no XSS", "No products match" in pg.inner_text("#results") and pg.evaluate("window.__x") is None)
    pg.fill("#q", "")

    pg.locator(".card", has_text="Triple").locator('[data-a="detail"]').click()
    check("detail dialog opens w/ PPLS link", pg.locator("dialog[open] a[href*='ordspub.epa.gov']").count() == 1)
    pg.click('dialog [data-a="toggle"]')
    check("select via dialog closes it and shows tray", pg.locator("dialog[open]").count() == 0 and pg.locator("#tray.show").count() == 1)
    pg.locator(".card", has_text="Glyphosate").locator('[data-a="toggle"]').click()
    pg.locator(".card", has_text="Auxin").locator('[data-a="toggle"]').click()
    check("3 selected", pg.locator("#tray .pill").count() == 3)
    check("selection in URL hash", "sel=" in pg.evaluate("location.hash"))

    pg.click('#tray [data-a="tab"][data-v="reports"]')
    check("comparison table", pg.locator("#report-body table th", has_text="Sample Triple").count() == 1)
    pg.click('[data-a="sub"][data-v="rotation"]')
    body = pg.inner_text("#report-body")
    check("rotation: 5 distinct groups... ", "distinct HRAC group" in body, body[:200])
    check("rotation: no repeat flag", pg.locator(".flag").count() == 0)
    pg.fill('[data-plan]', "Pre-emerge, April")
    check("plan note appears, input keeps focus", "Pre-emerge, April" in pg.inner_text("#report-body") and pg.evaluate("document.activeElement.dataset.plan !== undefined"))
    with pg.expect_download() as d:
        pg.click('[data-a="csv-report"]')
    csv = open(d.value.path()).read()
    check("CSV has header + 3 rows", len(csv.strip().splitlines()) == 4, csv)

    # ---- customizable report contents
    pg.click('[data-a="sub"][data-v="compare"]')
    check("resistance resources on by default", "Heap, I." in pg.inner_text("#report-body"))
    pg.uncheck('[data-opt="res"]')
    check("resistance resources can be turned off", "Heap, I." not in pg.inner_text("#report-body"))
    pg.check('[data-opt="res"]')
    check("standard: no CAS row", pg.locator("#report-body th", has_text="CAS numbers").count() == 0)
    pg.click('[data-a="preset"][data-v="ext"]')
    body = pg.inner_text("#report-body")
    check("extended: CAS, WSSA, cancelled, EPA link rows", all(t in body for t in ["CAS numbers", "1912-24-9", "Legacy WSSA groups", "Cancelled", "EPA label record link", "Mode-of-action descriptions"]), body[:300])
    pg.click('[data-a="preset"][data-v="min"]')
    check("minimal: no company/sites rows", pg.locator("#report-body th", has_text="Registered use sites").count() == 0 and pg.locator("#report-body th", has_text="Active ingredients").count() == 1)
    pg.click('[data-a="preset"][data-v="ext"]')
    pg.locator("details summary").click()
    pg.uncheck('[data-field="company"]')
    check("custom: unchecking a field removes its row", pg.locator("#report-body th", has_text=re.compile(r"^Company$")).count() == 0 and pg.locator("#report-body th", has_text="Company number").count() == 1 and "CAS numbers" in pg.inner_text("#report-body"))
    check("custom selection saved in URL", "preset=custom" in pg.evaluate("location.hash") and "fields=" in pg.evaluate("location.hash"))
    with pg.expect_download() as d:
        pg.click('[data-a="csv-report"]')
    rows = open(d.value.path()).read().strip().splitlines()
    check("CSV follows custom fields (no Company col, has CAS)", "Company" not in rows[0].split(",")[1:] and "CAS numbers" in rows[0], rows[0])
    with pg.expect_download() as d:
        pg.click('[data-a="json-report"]')
    import json as _j
    j = _j.load(open(d.value.path()))
    check("JSON export has full records", len(j) == 3 and "pplsUrl" in j[0] and "ais" in j[0])
    pg.click('[data-a="sub"][data-v="summary"]')
    check("summary honours custom fields", "CAS numbers" in pg.inner_text("#report-body") and pg.locator("#report-body th", has_text=re.compile(r"^Company$")).count() == 0)
    # restore standard for later checks
    pg.click('[data-a="preset"][data-v="std"]')
    pg2c = b.new_page(); pg2c.goto(base + "#tab=reports&sel=99999-2&preset=custom&fields=reg,cas&sub=summary"); pg2c.wait_for_selector(".sheet")
    t = pg2c.inner_text("#report-body")
    check("shared URL restores custom fields", "CAS numbers" in t and "1912-24-9" in t and "Signal word" not in t, t[:200]); pg2c.close()

    pg.click('nav [data-a="tab"][data-v="labels"]')
    check("3 labels rendered", pg.locator("#label-preview .label").count() == 3)
    pg.locator('[data-k="lot"]').first.fill("LOT-<b>42</b>")
    html = pg.inner_html("#label-preview")
    check("label lot escaped (no injected <b>)", "LOT-&lt;b&gt;42" in html and "<b>42</b>" not in html)
    check("label disclaimer present", "not the EPA-accepted label" in pg.inner_text("#label-preview"))
    pg.select_option('[data-f="size"]', "letter")
    check("letter size class", pg.locator(".label.letter").count() == 3)
    pg.check('[data-opt="labelCas"]')
    check("label CAS column", pg.locator("#label-preview .label th", has_text="CAS").count() == 3 and "1912-24-9" in pg.inner_text("#label-preview"))

    pg.click('nav [data-a="tab"][data-v="moa"]')
    check("MoA table lists groups", pg.locator("tbody tr").count() == 9)
    pg.click('nav [data-a="tab"][data-v="ingredients"]')
    check("ingredients table", pg.locator("tbody tr").count() == 9)
    pg.click('nav [data-a="tab"][data-v="about"]')
    check("about lists sources", "SAMPLE FIXTURE" in pg.inner_text("main"))

    # shared-URL round trip
    url = pg.url
    pg2 = b.new_page(); pg2.goto(url); pg2.wait_for_selector("nav")
    check("URL restores tab", pg2.locator("nav [aria-current=page]").inner_text().startswith("Sources"))
    pg2.close(); pg2 = b.new_page(); pg2.goto(base + "#tab=reports&sel=99999-1,99999-3"); pg2.wait_for_selector(".sheet")
    check("URL restores selection into report", pg2.locator("#report-body th", has_text="Sample Auxin 4SL").count() == 1)

    # print path
    pg.click('nav [data-a="tab"][data-v="reports"]')
    pg.evaluate("window.print = () => { window.__printed = document.querySelector('#print-root').innerHTML.length }")
    pg.click('[data-a="print"]')
    check("print fills #print-root", pg.evaluate("window.__printed") > 200)
    pg.emulate_media(media="print")
    pg.screenshot(path="/tmp/shot_print.png")
    pg.emulate_media(media="screen")
    pg.click('nav [data-a="tab"][data-v="labels"]'); pg.screenshot(path="/tmp/shot_labels.png", full_page=True)
    pg.click('nav [data-a="tab"][data-v="products"]'); pg.screenshot(path="/tmp/shot_products.png", full_page=True)

    # mobile
    m = b.new_page(viewport={"width": 390, "height": 800}); m.goto(base); m.wait_for_selector(".hero")
    check("no horizontal overflow on mobile", m.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
    m.screenshot(path="/tmp/shot_mobile.png")
    b.close()

check("no console/page errors", not errors, errors)
bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)

"""Optional UI smoke test with Playwright and installed Chromium."""

import os

from playwright.sync_api import sync_playwright

from tests.harness import server

with server() as (c, admin), sync_playwright() as pw:
    browser = pw.chromium.launch(
        executable_path=os.getenv("CHROMIUM") or None, args=["--no-sandbox"]
    )
    page = browser.new_page(viewport={"width": 1420, "height": 930})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6000)
    page.goto(str(c.base_url))
    page.locator("#demo").click()
    page.wait_for_selector("tr[data-id]")
    if os.getenv("UI_SNAPSHOT"):
        page.locator("#toast").wait_for(state="hidden")
        page.screenshot(path=os.environ["UI_SNAPSHOT"])
    page.locator("tr[data-id]").first.click()
    page.locator(".close").click()
    page.locator("#unlock").click()
    page.fill("[name=secret]", admin)
    page.click("#login")
    page.get_by_text("Lock admin").wait_for()
    for item in [
        "Playground",
        "Refund agent",
        "Prompts & evals",
        "Teams & keys",
        "Traces",
    ]:
        page.locator(f'[data-tab="{item}"]').click()
        if item == "Playground":
            page.check("#stream")
            page.click("#send")
            page.locator("#output").get_by_text("Paris", exact=False).wait_for()
        if item == "Refund agent":
            page.click("#runT101")
            page.locator("#activity").get_by_text("refund_order").first.wait_for()
            links = page.locator("#activity [data-trace]")
            assert links.count() == 3
            links.first.click()
            page.get_by_text("Request trace", exact=True).wait_for()
            page.click(".close")
        if item == "Prompts & evals":
            page.click("#start")
            page.get_by_text("queued", exact=True).or_(
                page.get_by_text("running", exact=True)
            ).or_(page.get_by_text("done", exact=True)).first.wait_for()
            for _ in range(20):
                if page.locator("details").count() == 4:
                    break
                page.wait_for_timeout(350)
                page.click("#refresh")
            assert page.locator("details [data-trace]").count() == 16
            page.locator("summary").first.click()
            page.locator("details [data-trace]").first.click()
            page.get_by_text("Request trace", exact=True).wait_for()
            page.click(".close")
        if item == "Teams & keys":
            page.click("#new")
            page.fill("input[name=name]", "Payments")
            page.click("#save")
            page.get_by_text("New team key").wait_for()
            page.click(".close")
    for width in (390, 360):
        page.set_viewport_size({"width": width, "height": 840})
        for tab, selector in [
            ("Overview", "#demo"), ("Playground", "#send"), ("Refund agent", "#runT101"),
            ("Prompts & evals", "#start"), ("Teams & keys", "#new"), ("Traces", "tr[data-id]"),
        ]:
            page.locator(f'[data-tab="{tab}"]').click()
            page.wait_for_selector(selector)
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (tab, width)
    assert not errors, errors
    browser.close()
    print("Browser smoke passed")

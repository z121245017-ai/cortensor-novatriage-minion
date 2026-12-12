"""Optional file:// regression suite. Run explicitly with the browser extra."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from novatriage_minion.cli import main
from novatriage_minion.reports import ASSETS, parse_report, render_report


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as runtime:
        instance = runtime.chromium.launch(executable_path=os.getenv("NOVATRIAGE_CHROMIUM"))
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(offline=True)
    tab = context.new_page()
    tab.set_default_timeout(4000)
    failures = []
    tab.on("pageerror", lambda error: failures.append(str(error)))
    tab.on("request", lambda req: failures.append(req.url) if req.url.startswith("http") else None)
    yield tab
    context.close()
    assert failures == []


def open_review(page, tmp_path, name="handoff"):
    path = tmp_path / f"{name} 复核.html"
    assert main(["report", "--sample", name, "-o", str(path)]) == 0
    page.goto(path.as_uri())
    return path


def test_keyboard_filter_persistence_and_new_revision(page, tmp_path):
    path = open_review(page, tmp_path)
    rows = page.locator("article:visible")
    assert rows.count() == 3
    page.keyboard.press("/")
    assert page.locator("#query").evaluate("node => node === document.activeElement")
    page.keyboard.type("l72")
    assert rows.count() == 1 and "Second approval" in rows.first.inner_text()
    rows.locator("input").check()
    page.locator("#open").check()
    assert page.locator("#empty").is_visible()
    page.keyboard.press("Escape")
    assert rows.count() == 3 and not page.locator("#open").is_checked()
    page.reload()
    assert page.locator("#total").inner_text() == "1 / 3"
    assert rows.nth(1).locator("input").is_checked()
    page.locator("#open").check()
    for remaining in (1, 0):
        rows.first.locator("input").check()
        assert rows.count() == remaining
    assert "Every finding" in page.locator("#empty").inner_text()
    page.locator("#reset").click()
    assert rows.count() == 3 and page.locator("article.reviewed").count() == 3

    # Same name and URL with different content must not inherit the previous checks.
    original = path.read_bytes()
    data = json.loads((ASSETS / "handoff.json").read_bytes())
    data["solidity_audit"]["findings"][0]["line"] = 20
    path.write_text(render_report(parse_report(json.dumps(data).encode()), "html"), encoding="utf-8")
    page.reload()
    assert page.locator("#total").inner_text() == "0 / 3"
    path.write_bytes(original)
    page.reload()
    assert page.locator("#total").inner_text() == "3 / 3"


def test_actual_downloads_match_cli_even_when_filtered(page, tmp_path):
    open_review(page, tmp_path)
    page.locator("article input").first.check()
    page.locator("#query").fill("rotation")
    assert page.locator("article:visible").count() == 1
    for button, ext in (("markdown", "md"), ("json", "json")):
        expected = tmp_path / f"expected.{ext}"
        assert main(["report", "--sample", "handoff", "-o", str(expected)]) == 0
        with page.expect_download() as event:
            page.locator("#" + button).click()
        download = event.value
        assert download.suggested_filename.endswith("." + ext)
        actual = tmp_path / download.suggested_filename
        download.save_as(actual)
        assert actual.read_bytes() == expected.read_bytes()
        assert b"QA-1842" in actual.read_bytes()
        if ext == "json":
            reopened = json.loads(actual.read_bytes())
            assert [r["line"] for r in reopened["solidity_audit"]["findings"]] == [18, 72, 201]


@pytest.mark.parametrize("width", [320, 390, 768, 1280])
def test_narrow_view_and_literal_text(page, tmp_path, width):
    page.set_viewport_size({"width": width, "height": 760})
    raw = json.loads((ASSETS / "handoff.json").read_bytes())
    raw["target_name"] = "工单 " + "A" * 180
    raw["solidity_audit"]["findings"][0]["snippet"] = "  <think>\n\n  </script><img>" + "z" * 250
    path = Path(tmp_path) / "literal.html"
    path.write_text(render_report(parse_report(json.dumps(raw).encode()), "html"), encoding="utf-8")
    page.goto(path.as_uri())
    assert page.locator("img").count() == 0
    assert page.locator("pre").first.text_content() == raw["solidity_audit"]["findings"][0]["snippet"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator("#json").is_visible()


@pytest.mark.parametrize("name", ["partial", "quiet"])
def test_empty_scan_and_missing_evidence_are_separate(page, tmp_path, name):
    open_review(page, tmp_path, name)
    assert "No findings" in page.locator("#empty").inner_text()
    assert page.locator("#progress").is_hidden()
    assert page.locator("#query").is_hidden()
    assert page.locator("#gaps").is_visible() == (name == "partial")
    if name == "partial":
        assert "USD 0.00" in page.locator("#evidence").inner_text()
        assert "timed out" in page.locator("#gaps").inner_text()
    else:
        assert page.locator("#verdict").inner_text() == "SCAN ONLY"


def test_corrupt_and_unavailable_browser_storage(page, tmp_path):
    open_review(page, tmp_path)
    page.locator("article input").first.check()
    for invalid in ("[0,99]", "not json", '["1"]'):
        page.evaluate("value => localStorage.setItem(localStorage.key(0), value)", invalid)
        page.reload()
        assert page.locator("#total").inner_text() == "0 / 3"
        assert "could be restored" in page.locator("#storage").inner_text()

    page.add_init_script(
        "Object.defineProperty(window, 'localStorage', {get(){throw Error('disabled')}})"
    )
    page.reload()
    page.locator("article input").first.check()
    assert page.locator("#total").inner_text() == "1 / 3"
    assert "Storage unavailable" in page.locator("#storage").inner_text()
    page.reload()
    assert page.locator("#total").inner_text() == "0 / 3"

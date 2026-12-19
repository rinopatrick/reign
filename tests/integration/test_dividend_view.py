"""Chromium checks for synthetic per-holding dividend receipts."""

from asyncio import Event, wait_for
from os import getenv
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[2] / "src/reign/static"
ORIGIN = "http://reign.test"
FIXTURES = {
    "/api/dashboard/summary": {"month_income": 0, "month_expense": 0, "month_net": 0},
    "/api/reports/sankey": {"links": []},
    "/api/profiles": ["default", "work", "other"],
    "/api/accounts": [{"id": 1, "name": "Synthetic account"}],
    "/api/holdings/allocation": {"total": 0, "slices": []},
}


def _holding(holding_id, symbol):
    return {
        "id": holding_id,
        "symbol": symbol,
        "units": "2",
        "cost_basis": "3.00",
        "current_price": "4.00",
        "currency": "USD",
        "value": "8.00",
        "pnl": "2.00",
    }


@pytest.fixture
async def dividend_browser():
    playwright = pytest.importorskip("playwright.async_api")
    async with playwright.async_playwright() as engine:
        try:
            browser = await engine.chromium.launch(executable_path=getenv("REIGN_TEST_CHROMIUM"))
        except playwright.Error as exc:
            if "Executable doesn't exist" not in str(exc):
                raise
            pytest.skip("Install Playwright Chromium to run the browser test")
        async with browser:
            page = await browser.new_page(service_workers="block")
            await page.add_init_script("localStorage.setItem('reign_profile', 'work')")
            state = {
                "receipts": {},
                "posts": [],
                "read_error": False,
                "save_error": False,
                "hold": False,
            }
            events = {
                key: Event()
                for key in (
                    "history_started",
                    "switch_started",
                    "release_history",
                    "release_switch",
                )
            }
            await page.route("**/*", lambda route: _route_fixture(route, state, events))
            await page.goto(ORIGIN)
            await page.get_by_text("No transactions yet.", exact=False).wait_for()
            await page.get_by_role("link", name="Invest").click()
            yield page, playwright.expect, state, events


async def _route_fixture(route, state, events):
    request = route.request
    url = urlsplit(request.url)
    profile = request.headers.get("x-reign-profile")
    path = url.path
    if request.method == "POST":
        state["posts"].append((path, profile, request.post_data_json))
    if url.netloc != "reign.test":
        await route.fulfill(body="window.tailwind ||= {};")
    elif path == "/":
        await route.fulfill(path=STATIC / "index.html")
    elif path == "/static/app.js":
        await route.fulfill(path=STATIC / "app.js")
    elif path == "/api/profiles" and request.method == "POST":
        events["switch_started"].set()
        await events["release_switch"].wait()
        await route.fulfill(json={"slug": "other"})
    elif path == "/api/holdings":
        name = "OTHER" if profile == "other" else "ALPHA"
        await route.fulfill(json=state.get("holdings", [_holding(1, name), _holding(2, "BETA")]))
    elif path.endswith("/income"):
        await _income_fixture(route, state, events, profile, path)
    elif path.startswith("/api/"):
        await route.fulfill(json=FIXTURES.get(path, []))
    else:
        await route.fulfill(status=404)


async def _income_fixture(route, state, events, profile, path):
    holding_id = int(path.split("/")[-2])
    key = (profile, holding_id)
    rows = state["receipts"].setdefault(key, [])
    if route.request.method == "POST":
        if state["save_error"]:
            await route.fulfill(status=409, json={"detail": "Holding is unavailable."})
            return
        row = {"id": len(rows) + 1, "holding_id": holding_id, **route.request.post_data_json}
        rows.append(row)
        await route.fulfill(status=201, json=row)
        return
    if state["hold"] and profile == "work" and holding_id == 1:
        events["history_started"].set()
        await events["release_history"].wait()
    if state["read_error"]:
        await route.fulfill(status=500)
        return
    await route.fulfill(
        json={
            "receipts": rows,
            "totals_by_currency": {row["currency"]: row["amount"] for row in rows},
        }
    )


async def _open_alpha(page):
    button = page.get_by_role("button", name="Dividend receipts for ALPHA")
    await button.focus()
    await button.press("Enter")
    return page.get_by_role("region", name="Paid dividends for ALPHA")


async def _fill_and_save(panel, amount, currency="USD"):
    await panel.get_by_label("Paid date").fill("2026-12-18")
    await panel.get_by_label("Amount").fill(amount)
    await panel.get_by_label("Currency").select_option(currency)
    await panel.get_by_role("button", name="Record dividend").click()


async def test_dividend_add_is_exact_per_currency_and_never_posts_cash(dividend_browser):
    page, expect, state, _ = dividend_browser
    panel = await _open_alpha(page)
    pnl = page.get_by_text("Unrealized P/L", exact=True).locator("..")
    before = await pnl.inner_text()
    await expect(panel.get_by_text("No dividends recorded", exact=False)).to_be_visible()

    await _fill_and_save(panel, "9007199254740993.01")
    await expect(panel.get_by_role("status")).to_have_text("Dividend recorded.")
    await expect(panel.get_by_text("USD 9007199254740993.01", exact=False).first).to_be_visible()
    await _fill_and_save(panel, "1234.50", "IDR")
    await expect(panel.get_by_text("IDR 1234.50", exact=False).first).to_be_visible()
    await expect(panel.get_by_text("USD 9007199254740993.01", exact=False).first).to_be_visible()
    assert state["posts"] == [
        (
            "/api/holdings/1/income",
            "work",
            {"paid_on": "2026-12-18", "amount": "9007199254740993.01", "currency": "USD"},
        ),
        (
            "/api/holdings/1/income",
            "work",
            {"paid_on": "2026-12-18", "amount": "1234.50", "currency": "IDR"},
        ),
    ]
    await expect(pnl).to_have_text(before)


async def test_dividend_view_recovers_from_load_error_and_validates_save(dividend_browser):
    page, expect, state, _ = dividend_browser
    state["read_error"] = True
    panel = await _open_alpha(page)
    await expect(panel.get_by_text("Could not load dividend history.")).to_be_visible()
    state["read_error"] = False
    await panel.get_by_role("button", name="Retry history").click()
    await expect(panel.get_by_text("No dividends recorded", exact=False)).to_be_visible()

    await _fill_and_save(panel, "0")
    await expect(panel.get_by_role("status")).to_have_text("Enter an amount greater than zero.")
    assert not state["posts"]
    state["save_error"] = True
    await _fill_and_save(panel, "12.50")
    await expect(panel.get_by_role("status")).to_contain_text("Holding is unavailable.")
    await expect(panel.get_by_label("Amount")).to_have_value("12.50")
    await expect(panel.get_by_text("No dividends recorded", exact=False)).to_be_visible()
    assert [post[0] for post in state["posts"]] == ["/api/holdings/1/income"]


async def test_dividend_panel_drops_stale_history_and_blocks_save_during_profile_switch(
    dividend_browser,
):
    page, expect, state, events = dividend_browser
    state["hold"] = True
    state["receipts"][("work", 1)] = [
        {"id": 1, "holding_id": 1, "paid_on": "2026-12-18", "amount": "99.99", "currency": "USD"}
    ]
    panel = await _open_alpha(page)
    await wait_for(events["history_started"].wait(), 5)
    await page.locator("#profile-select").select_option("other")
    await wait_for(events["switch_started"].wait(), 5)

    await _fill_and_save(panel, "125.25")
    async with page.expect_response(
        lambda response: response.url.endswith("/api/holdings/1/income")
    ):
        events["release_history"].set()
    assert [post[0] for post in state["posts"]] == ["/api/profiles"]
    await expect(panel.get_by_text("99.99", exact=False)).to_have_count(0)

    events["release_switch"].set()
    await page.get_by_role("button", name="Dividend receipts for OTHER").click()
    other = page.get_by_role("region", name="Paid dividends for OTHER")
    await expect(other.get_by_text("No dividends recorded", exact=False)).to_be_visible()


async def test_portfolio_summary_keeps_mixed_currencies_separate(dividend_browser):
    page, expect, state, _ = dividend_browser
    local = _holding(3, "LOCAL")
    local.update(currency="IDR", value="10000", pnl="-100")
    state["holdings"] = [_holding(1, "ALPHA"), local]
    await page.evaluate("renderView('invest')")
    summary = page.get_by_text("Portfolio Value", exact=True).locator("..")
    pnl = page.get_by_text("Unrealized P/L", exact=True).locator("..")
    await expect(summary.get_by_text("Rp 10.000", exact=True)).to_be_visible()
    await expect(summary.get_by_text("USD 8.00", exact=True)).to_be_visible()
    await expect(summary.get_by_text("without conversion", exact=False)).to_be_visible()
    await expect(pnl.get_by_text("\u2212Rp 100", exact=True)).to_be_visible()
    await expect(pnl.get_by_text("+USD 2.00", exact=True)).to_be_visible()
    await expect(page.locator("#allocChart")).to_have_count(0)
    await expect(summary.get_by_text("Rp 10.008", exact=True)).to_have_count(0)

    state["holdings"] = [_holding(1, "ALPHA")]
    await page.evaluate("renderView('invest')")
    await expect(page.locator("#allocChart")).to_have_count(1)
    await expect(summary.get_by_text("USD 8.00", exact=True)).to_be_visible()
    await expect(summary.get_by_text("without conversion", exact=False)).to_have_count(0)

"""Browser smoke with an offline API fixture. Run `playwright install chromium --only-shell` first."""

from asyncio import Event, wait_for
from datetime import date, timedelta
from os import getenv
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATIC_ROOT = Path(__file__).resolve().parents[2] / "src/reign/static"
ORIGIN = "http://reign.test"
AS_OF = date(2026, 12, 18)
ACCOUNTS = [
    {"id": 1, "name": "USD savings", "currency": "USD"},
    {"id": 2, "name": "IDR spending", "currency": "IDR"},
]
OPENING = {1: "9007199254740993.01", 2: "-2000.15"}


def _projection(account_id, *, empty=False):
    account = ACCOUNTS[account_id - 1]
    return {
        "account_id": account_id,
        "currency": account["currency"],
        "as_of": AS_OF.isoformat(),
        "opening_balance": OPENING[account_id],
        "days": []
        if empty
        else [
            {
                "date": (AS_OF + timedelta(days=offset)).isoformat(),
                "change": "-1" if offset == 1 else "0.00",
                "closing_balance": "9007199254740992.01" if account_id == 1 else "-2001.15",
            }
            for offset in range(1, 31)
        ],
    }


@pytest.fixture
async def forecast_page():
    playwright = pytest.importorskip("playwright.async_api")
    async with playwright.async_playwright() as engine:
        try:
            browser = await engine.chromium.launch(executable_path=getenv("REIGN_TEST_CHROMIUM"))
        except playwright.Error as error:
            if "Executable doesn't exist" not in str(error):
                raise
            pytest.skip("Install Chromium with playwright install chromium --only-shell")
        async with browser:
            page = await browser.new_page(
                timezone_id="America/Los_Angeles", service_workers="block"
            )
            state = {"mode": "available"}
            methods = []
            page_errors = []
            fetching_idr = Event()
            release_idr = Event()

            page.on("pageerror", page_errors.append)
            # Let a stale IDR response complete even after the fetch has been cancelled.
            await page.add_init_script("""
              const nativeFetch = window.fetch.bind(window);
              window.fetch = (url, options = {}) =>
                nativeFetch(url, url === '/api/forecast/accounts/2'
                  ? { ...options, signal: undefined }
                  : options);
            """)

            async def route_fixture(route):
                url = urlsplit(route.request.url)
                if url.netloc != "reign.test":
                    await route.fulfill(body="window.tailwind ||= {};")
                elif url.path == "/":
                    await route.fulfill(path=STATIC_ROOT / "index.html")
                elif url.path == "/static/app.js":
                    await route.fulfill(path=STATIC_ROOT / "app.js")
                elif url.path.startswith("/api/"):
                    methods.append(route.request.method)
                    await _fixture_api(route, url.path, state, fetching_idr, release_idr)
                else:
                    await route.fulfill(status=404)

            await page.route("**/*", route_fixture)
            await page.goto(ORIGIN)
            await page.get_by_text("No transactions yet.", exact=False).wait_for()
            yield page, playwright.expect, state, fetching_idr, release_idr, methods, page_errors


def _projection_for_mode(account_id, mode):
    projection = _projection(account_id, empty=mode == "no-days")
    if mode == "balance-highlights":
        closing = (
            ("9007199254740993.01", "9007199254740993.00")
            if account_id == 1
            else ("-0.00", "-0.01", "0.00", "-100.53")
        )
        for index, day in enumerate(projection["days"]):
            day["closing_balance"] = closing[min(index, len(closing) - 1)]
    return projection


async def _fixture_api(route, path, state, fetching_idr, release_idr):
    if path == "/api/accounts":
        if state["mode"] == "account-error":
            await route.fulfill(status=500)
        else:
            await route.fulfill(json=[] if state["mode"] == "no-accounts" else ACCOUNTS)
    elif path == "/api/forecast":
        await route.fulfill(json={"months": [], "recurring": []})
    elif path.startswith("/api/forecast/accounts/"):
        account_id = int(path.rsplit("/", 1)[1])
        if account_id == 2:
            fetching_idr.set()
            await release_idr.wait()
        if state["mode"] == "forecast-error":
            await route.fulfill(status=500)
        else:
            await route.fulfill(json=_projection_for_mode(account_id, state["mode"]))
    elif path == "/api/dashboard/summary":
        await route.fulfill(json={"month_income": 0, "month_expense": 0, "month_net": 0})
    elif path == "/api/reports/sankey":
        await route.fulfill(json={"links": []})
    elif path == "/api/profiles":
        await route.fulfill(json=["default"])
    else:
        await route.fulfill(json=[])


async def test_account_forecast_is_read_only_keyboard_accessible_and_race_safe(forecast_page):
    page, expect, _, fetching_idr, release_idr, methods, page_errors = forecast_page
    await page.get_by_role("link", name="Forecast").click()
    await expect(page.get_by_role("heading", name="3-Month Cash Flow Forecast")).to_be_visible()
    picker = page.get_by_role("combobox", name="Account")
    table = page.get_by_role("table", name="30-day account balance forecast")
    await expect(table.locator("tbody tr")).to_have_count(30)
    await expect(table.locator("tbody tr").first.get_by_role("rowheader")).to_have_text(
        "19 Dec 2026"
    )
    await expect(table.locator("tbody tr").last.get_by_role("rowheader")).to_have_text(
        "17 Jan 2027"
    )
    await expect(table.get_by_text("USD 9,007,199,254,740,993.01", exact=True)).to_be_visible()
    await expect(table.get_by_text("-USD 1.00", exact=True)).to_be_visible()
    await expect(
        page.get_by_text("Excludes future-dated ledger entries,", exact=False)
    ).to_be_visible()

    await picker.focus()
    await page.keyboard.press("ArrowDown")
    await expect(picker).to_have_value("2")
    await wait_for(fetching_idr.wait(), 5)
    await expect(table).to_have_count(0)

    await page.keyboard.press("ArrowUp")
    await expect(picker).to_have_value("1")
    await expect(table.locator("tbody tr")).to_have_count(30)
    async with page.expect_response("**/api/forecast/accounts/2"):
        release_idr.set()
    await expect(table.get_by_text("USD 9,007,199,254,740,993.01", exact=True)).to_be_visible()

    await picker.select_option("2")
    await expect(table.get_by_text("-Rp\u00a02.000,15", exact=True)).to_be_visible()
    assert set(methods) == {"GET"}
    assert not page_errors


async def test_account_forecast_distinguishes_load_failure_from_empty_data(forecast_page):
    page, expect, state, *_ = forecast_page
    nav = page.get_by_role("link", name="Forecast")
    region = page.get_by_role("region", name="30-Day Account Balance Forecast")
    status = region.get_by_role("status")
    for mode, expected in (
        ("no-accounts", "No accounts available."),
        ("account-error", "Could not load accounts."),
        ("no-days", "No forecast dates are available for this account."),
        ("forecast-error", "Could not load this account forecast."),
    ):
        state["mode"] = mode
        await nav.click()
        await expect(status).to_contain_text(expected)
        await expect(region.get_by_role("table")).to_have_count(0)
        await expect(page.get_by_role("heading", name="3-Month Cash Flow Forecast")).to_be_visible()


async def test_account_forecast_balance_highlights_use_first_negative_and_exact_decimals(
    forecast_page,
):
    page, expect, state, _, release_idr, methods, page_errors = forecast_page
    state["mode"] = "balance-highlights"
    await page.get_by_role("link", name="Forecast").click()
    highlights = page.get_by_role("region", name="Projected balance highlights")
    await expect(
        highlights.get_by_text("Lowest projected closing balance", exact=True)
    ).to_be_visible()
    await expect(highlights.get_by_text("USD 9,007,199,254,740,993.00", exact=True)).to_be_visible()
    await expect(highlights.locator("time").first).to_have_attribute("datetime", "2026-12-20")
    await expect(highlights.locator("time").first).to_have_text("20 Dec 2026")
    await expect(highlights.get_by_text("None in the next 30 days.", exact=True)).to_be_visible()
    await expect(highlights.locator("time")).to_have_count(1)

    release_idr.set()
    await page.get_by_role("combobox", name="Account").select_option("2")
    await expect(highlights.get_by_text("-Rp\u00a0100,53", exact=True)).to_be_visible()
    await expect(highlights.get_by_text("-Rp\u00a00,01", exact=True)).to_be_visible()
    await expect(highlights.locator("time").nth(0)).to_have_attribute("datetime", "2026-12-22")
    await expect(highlights.locator("time").nth(1)).to_have_attribute("datetime", "2026-12-20")
    assert set(methods) == {"GET"}
    assert not page_errors

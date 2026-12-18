"""An older Dashboard request must not render over the user's new view."""

import json
from asyncio import Event, wait_for
from os import getenv
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATIC_ROOT = Path(__file__).resolve().parents[2] / "src/reign/static"
ORIGIN = "http://reign.test"
DASHBOARD_API = {
    "/api/profiles": ["default"],
    "/api/dashboard/summary": {"month_income": "100", "month_expense": "0", "month_net": "100"},
    "/api/dashboard/categories": [],
    "/api/dashboard/trends": [],
    "/api/transactions": [],
    "/api/recurring": [],
    "/api/budgets": [],
    "/api/reports/sankey": {"links": []},
    "/api/forecast": {
        "months": [{"label": "Jan 2028", "income": "100", "expense": "0", "net": "100"}],
        "recurring": [],
    },
}


@pytest.mark.parametrize(
    ("pending_path", "status"),
    [
        pytest.param("/api/budgets", 200, id="dashboard-data-arrives"),
        pytest.param("/api/reports/sankey", 200, id="dashboard-sankey-arrives"),
        pytest.param("/api/dashboard/summary", 503, id="dashboard-request-fails"),
    ],
)
async def test_forecast_stays_visible_when_old_dashboard_finishes(pending_path, status):
    playwright = pytest.importorskip("playwright.async_api")
    async with playwright.async_playwright() as engine:
        try:
            browser = await engine.chromium.launch(executable_path=getenv("REIGN_TEST_CHROMIUM"))
        except playwright.Error as error:
            if "Executable doesn't exist" not in str(error):
                raise
            pytest.skip("Install Chromium with playwright install chromium --only-shell")
        async with browser:
            request_started = Event()
            release_request = Event()
            page = await browser.new_page(service_workers="block")
            page_errors = []
            page.on("pageerror", page_errors.append)
            await page.add_init_script(
                f"window.pendingPath = {json.dumps(pending_path)};\n"
                """
                const originalFetch = window.fetch.bind(window);
                window.fetch = async (...args) => {
                  const response = await originalFetch(...args);
                  if (new URL(args[0], location.href).pathname !== window.pendingPath) {
                    return response;
                  }
                  const method = response.ok ? 'json' : 'text';
                  const read = response[method].bind(response);
                  response[method] = async () => {
                    try { return await read(); }
                    finally {
                      setTimeout(() => { document.body.dataset.lateDashboardRead = 'yes'; }, 0);
                    }
                  };
                  return response;
                };
                """
            )

            async def serve(route):
                path = urlsplit(route.request.url).path
                if not route.request.url.startswith(ORIGIN + "/"):
                    await route.fulfill(
                        body="window.tailwind ||= {}; window.Chart ||= class { destroy() {} };",
                        content_type="application/javascript",
                    )
                elif path == "/":
                    await route.fulfill(path=STATIC_ROOT / "index.html")
                elif path == "/static/app.js":
                    await route.fulfill(path=STATIC_ROOT / "app.js")
                elif path == pending_path:
                    request_started.set()
                    await release_request.wait()
                    await route.fulfill(status=status, json=DASHBOARD_API[path])
                else:
                    await route.fulfill(json=DASHBOARD_API.get(path, []))

            await page.route("**/*", serve)
            try:
                await page.goto(ORIGIN, wait_until="domcontentloaded")
                await wait_for(request_started.wait(), 5)
                await page.get_by_role("link", name="Forecast").click()
                forecast = page.get_by_role("heading", name="3-Month Cash Flow Forecast")
                await playwright.expect(forecast).to_be_visible()
                release_request.set()
                await page.wait_for_selector('body[data-late-dashboard-read="yes"]')
                await playwright.expect(forecast).to_be_visible(timeout=1000)
                await playwright.expect(page.locator("#content")).not_to_contain_text("Error:")
                assert not page_errors
            finally:
                release_request.set()

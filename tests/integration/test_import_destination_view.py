"""Browser regressions for selecting and pinning the Statement import destination."""

from asyncio import Event, wait_for
from os import getenv
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[2] / "src/reign/static"
ORIGIN = "http://reign.test"
FIXED_RESPONSES = {
    "/api/dashboard/summary": {"month_income": 0, "month_expense": 0, "month_net": 0},
    "/api/reports/sankey": {"links": []},
    "/api/profiles": ["default", "work", "other"],
}
CSV_BYTES = b"date,description,amount\n2026-12-18,Synthetic purchase,-12\n"
FILE = {"name": "synthetic.csv", "mimeType": "text/csv", "buffer": CSV_BYTES}
ACCOUNTS = [{"id": 1, "name": "Cash"}, {"id": 2, "name": "Savings"}]
REVISION = "a" * 64
PREVIEW = {
    "total": 1,
    "review_revision": REVISION,
    "review_count": 1,
    "review_bulk_only": False,
    "review_totals": {"IDR": "-12.00"},
    "format": "generic",
    "preview": [
        {
            "date": "2026-12-18",
            "description": "Synthetic purchase",
            "amount": "-12.00",
            "currency": "IDR",
            "row_index": 0,
            "category": None,
        }
    ],
}


@pytest.fixture
async def import_browser():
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
            state = {
                "hold": False,
                "single": False,
                "imports": [],
                "paths": [],
                "preview": PREVIEW,
                "preview_status": 200,
            }
            events = {
                key: Event() for key in ("preview", "profile", "reply_preview", "reply_profile")
            }
            await page.add_init_script("localStorage.setItem('reign_profile', 'work')")
            await page.route("**/*", lambda route: _fixture_route(route, state, events))
            await page.goto(ORIGIN)
            await page.get_by_text("No transactions yet.", exact=False).wait_for()
            yield page, playwright.expect, state, events


async def _fixture_route(route, state, events):
    request = route.request
    url = urlsplit(request.url)
    profile = request.headers.get("x-reign-profile")
    if url.netloc != "reign.test":
        await route.fulfill(body="window.tailwind ||= {};")
    elif url.path == "/":
        await route.fulfill(path=STATIC / "index.html")
    elif url.path == "/static/app.js":
        await route.fulfill(path=STATIC / "app.js")
    elif url.path == "/api/profiles" and request.method == "POST":
        events["profile"].set()
        if state["hold"]:
            await events["reply_profile"].wait()
        await route.fulfill(json={"slug": "other"})
    elif url.path == "/api/accounts":
        accounts = [{"id": 1, "name": "Other Cash"}] if profile == "other" else ACCOUNTS
        await route.fulfill(json=accounts[:1] if state["single"] else accounts)
    elif url.path in ("/api/transactions/import", "/api/transactions/import-ofx"):
        state["paths"].append(url.path)
        query = parse_qs(url.query)
        dry_run = query.get("dry_run") == ["true"]
        assert query["review"] == ["true"]
        state["imports"].append(
            (query["account_id"][0], profile, dry_run, request.post_data_buffer)
        )
        if dry_run:
            events["preview"].set()
            if state["hold"]:
                await events["reply_preview"].wait()
        await route.fulfill(
            status=state["preview_status"] if dry_run else 200,
            json=state["preview"]
            if dry_run
            else {"imported": 1, "skipped": 0, "message": "Imported 1 row."},
        )
    elif url.path.startswith("/api/"):
        await route.fulfill(json=FIXED_RESPONSES.get(url.path, []))
    else:
        await route.fulfill(status=404)


async def _open_transactions(page):
    await page.get_by_role("link", name="Transactions").click()
    picker = page.get_by_role("combobox", name="Statement import destination")
    await picker.wait_for()
    return picker


async def test_import_uses_same_profile_account_and_file_for_preview_and_commit(import_browser):
    page, expect, state, _ = import_browser
    picker = await _open_transactions(page)
    button = page.get_by_role("button", name="Import statement")
    status = page.locator("#import-status")
    await expect(picker).to_have_value("")
    await expect(button).to_be_disabled()

    file_input = page.locator("#tx-import-file")
    await file_input.set_input_files(FILE)
    await expect(status).to_contain_text("Choose an account")
    assert not state["imports"]

    await page.locator("#tx-account-filter").select_option("1")
    await expect(picker).to_have_value("1")
    await picker.select_option("2")

    await file_input.set_input_files(FILE)
    review = page.get_by_role("region", name="Review CSV statement for Savings")
    await expect(review).to_be_visible()
    assert len(state["imports"]) == 1 and state["imports"][0][2]
    await review.get_by_role("button", name="Import selected rows").click()
    await expect(status).to_contain_text("Destination: Savings")
    assert REVISION.encode() in state["imports"][-1][3]
    assert [entry[:3] for entry in state["imports"]] == [
        ("2", "work", True),
        ("2", "work", False),
    ]
    assert all(
        b'filename="synthetic.csv"' in body and CSV_BYTES in body for *_, body in state["imports"]
    )


async def test_cancel_leaves_ledger_unmodified_and_single_account_defaults(import_browser):
    page, expect, state, _ = import_browser
    state["single"] = True
    picker = await _open_transactions(page)
    await expect(picker).to_have_value("1")

    await page.locator("#tx-import-file").set_input_files(FILE)
    await page.get_by_role("button", name="Cancel review").click()
    await expect(page.locator("#import-status")).to_contain_text("No transactions added")
    assert [entry[:3] for entry in state["imports"]] == [("1", "work", True)]


async def test_profile_change_while_preview_pending_never_commits(import_browser):
    page, expect, state, events = import_browser
    state["hold"] = True
    picker = await _open_transactions(page)
    await picker.select_option("2")

    prompts = []

    async def unexpected_dialog(dialog):
        prompts.append(dialog.message)
        await dialog.dismiss()

    page.on("dialog", unexpected_dialog)
    await page.locator("#tx-import-file").set_input_files(FILE)
    await wait_for(events["preview"].wait(), 5)
    await page.locator("#profile-select").select_option("other")
    await wait_for(events["profile"].wait(), 5)

    events["reply_preview"].set()
    await expect(page.locator("#import-status")).to_contain_text("profile changed")
    assert [entry[:3] for entry in state["imports"]] == [("2", "work", True)]
    assert not prompts

    events["reply_profile"].set()
    await expect(picker.locator("option").last).to_have_text("Other Cash")


async def test_qfx_import_pins_destination_and_displays_statement_currency(import_browser):
    page, expect, state, _ = import_browser
    ofx_bytes = b"<OFX>Synthetic USD statement</OFX>"
    state["preview"] = {
        **PREVIEW,
        "format": "ofx",
        "total": 2,
        "skipped": 1,
        "review_totals": {"USD": "-12.00"},
        "preview": [{**PREVIEW["preview"][0], "currency": "USD"}],
    }
    picker = await _open_transactions(page)
    await picker.select_option("2")

    await page.locator("#tx-import-file").set_input_files(
        {"name": "statement.QFX", "mimeType": "application/octet-stream", "buffer": ofx_bytes}
    )
    review = page.get_by_role("region", name="Review QFX statement for Savings")
    await expect(review).to_be_visible()
    assert len(state["imports"]) == 1 and state["imports"][0][2]
    await expect(review.get_by_role("status")).to_contain_text("USD -12.00")
    await expect(review.get_by_role("status")).to_contain_text("1 already imported")
    await review.get_by_role("button", name="Import selected rows").click()
    await expect(page.locator("#import-status")).to_contain_text("Destination: Savings")
    assert state["paths"] == ["/api/transactions/import-ofx"] * 2
    assert [entry[:3] for entry in state["imports"]] == [("2", "work", True), ("2", "work", False)]
    assert all(
        b'filename="statement.QFX"' in body and ofx_bytes in body for *_, body in state["imports"]
    )


async def test_unsupported_duplicate_and_rejected_statements_never_commit(import_browser):
    page, expect, state, _ = import_browser
    picker = await _open_transactions(page)
    await picker.select_option("1")
    file_input = page.locator("#tx-import-file")
    status = page.locator("#import-status")
    dialogs = []

    async def unexpected_dialog(dialog):
        dialogs.append(dialog.message)
        await dialog.dismiss()

    page.on("dialog", unexpected_dialog)
    await file_input.set_input_files({**FILE, "name": "unsupported.txt"})
    await expect(status).to_contain_text("Choose a CSV, OFX, or QFX statement")
    assert not state["imports"]

    state["preview"] = {
        **PREVIEW,
        "format": "ofx",
        "total": 2,
        "skipped": 2,
        "preview": [],
        "review_count": 0,
    }
    await file_input.set_input_files({**FILE, "name": "existing.ofx"})
    await expect(status).to_contain_text("No new transactions to import. Already imported: 2.")
    assert [entry[:3] for entry in state["imports"]] == [("1", "work", True)]

    state["preview"] = {"detail": "This OFX/QFX file contains multiple accounts."}
    state["preview_status"] = 422
    await file_input.set_input_files({**FILE, "name": "multi.ofx"})
    await expect(status).to_contain_text("multiple accounts")
    assert [entry[:3] for entry in state["imports"]] == [("1", "work", True)] * 2
    assert not dialogs


async def test_review_excluding_rows_updates_native_currency_totals_and_submits_selection(
    import_browser,
):
    page, expect, state, _ = import_browser
    state["preview"] = {
        **PREVIEW,
        "total": 2,
        "review_count": 2,
        "preview": [
            PREVIEW["preview"][0],
            {
                **PREVIEW["preview"][0],
                "row_index": 1,
                "description": "Synthetic refund",
                "amount": "2.50",
                "currency": "USD",
            },
        ],
    }
    picker = await _open_transactions(page)
    await picker.select_option("1")
    await page.locator("#tx-import-file").set_input_files(FILE)
    review = page.get_by_role("region", name="Review CSV statement for Cash")
    summary = review.get_by_role("status")
    keep_purchase = review.get_by_role("checkbox", name="Include Synthetic purchase")
    keep_refund = review.get_by_role("checkbox", name="Include Synthetic refund")
    save = review.get_by_role("button", name="Import selected rows")
    await expect(summary).to_contain_text("2 of 2 rows selected")
    await expect(summary).to_contain_text("IDR -12.00")
    await expect(summary).to_contain_text("USD 2.50")
    await keep_refund.uncheck()
    await keep_purchase.uncheck()
    await expect(save).to_be_disabled()
    assert len(state["imports"]) == 1
    await keep_purchase.check()
    await expect(summary).to_contain_text("1 of 2 rows selected")
    await expect(summary).not_to_contain_text("USD")
    await save.click()
    await expect(page.locator("#import-status")).to_contain_text("Destination: Cash")
    assert [request[:3] for request in state["imports"]] == [
        ("1", "work", True),
        ("1", "work", False),
    ]
    payload = state["imports"][-1][3]
    assert b'name="review_revision"' in payload and REVISION.encode() in payload
    assert b'name="exclude_rows"' in payload and b"[1]" in payload


async def test_bulk_review_labels_limited_sample_and_explicitly_confirms_all_rows(import_browser):
    page, expect, state, _ = import_browser
    state["preview"] = {**PREVIEW, "review_bulk_only": True, "review_count": 201, "total": 201}
    picker = await _open_transactions(page)
    await picker.select_option("2")
    shown = []

    async def confirm(dialog):
        shown.append(dialog.message)
        assert len(state["imports"]) == 1
        await dialog.accept()

    page.once("dialog", confirm)
    await page.locator("#tx-import-file").set_input_files(FILE)
    await expect(page.locator("#import-status")).to_contain_text("Destination: Savings")
    assert "201 new transactions" in shown[0] and "All new rows will be imported" in shown[0]
    assert b'name="review_revision"' in state["imports"][-1][3]

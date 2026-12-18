"""Account cash-balance forecast through Reign's actual API."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient

from reign.api.app import app


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def _create(client, route, *, headers=None, **payload):
    response = await client.post(f"/api/{route}", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


async def test_forecast_uses_account_ledger_and_clamps_month_end(client):
    account = await _create(client, "accounts", name="Checking", initial_balance="200.00")
    other = await _create(client, "accounts", name="Cash on hand")
    await _create(
        client,
        "transactions",
        account_id=account["id"],
        date="2028-01-30",
        description="Lunch",
        amount="-20.00",
    )
    await _create(
        client,
        "transactions/transfer",
        from_account_id=account["id"],
        to_account_id=other["id"],
        date="2028-01-30",
        amount="10.00",
    )
    await _create(
        client,
        "recurring",
        account_id=account["id"],
        description="Monthly fee",
        day_of_month=31,
        amount="-25.00",
    )

    endpoint = f"/api/forecast/accounts/{account['id']}?as_of=2028-01-30"
    response = await client.get(endpoint)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["account_id"] == account["id"]
    assert data["currency"] == "IDR"
    assert data["as_of"] == "2028-01-30"
    assert isinstance(data["opening_balance"], str)
    assert Decimal(data["opening_balance"]) == Decimal("170.00")
    days = data["days"]
    assert len(days) == 30
    assert days[0]["date"] == "2028-01-31"
    assert Decimal(days[0]["change"]) == Decimal("-25.00")
    assert Decimal(days[0]["closing_balance"]) == Decimal("145.00")
    assert days[1]["date"] == "2028-02-01"
    assert Decimal(days[1]["change"]) == 0
    assert Decimal(days[1]["closing_balance"]) == Decimal("145.00")
    assert days[-1]["date"] == "2028-02-29"
    assert Decimal(days[-1]["change"]) == Decimal("-25.00")
    assert Decimal(days[-1]["closing_balance"]) == Decimal("120.00")

    recipient = await client.get(f"/api/forecast/accounts/{other['id']}?as_of=2028-01-30")
    assert recipient.status_code == 200, recipient.text
    assert Decimal(recipient.json()["opening_balance"]) == Decimal("10.00")


async def test_forecast_excludes_outside_ledger_and_templates_and_writes_nothing(client):
    account = await _create(client, "accounts", name="Selected", initial_balance="100.15")
    other = await _create(client, "accounts", name="Other")
    account_id = account["id"]
    for tx_account, currency, tx_date, amount in (
        (account_id, "IDR", "2028-04-01", "0.10"),
        (account_id, "IDR", "2028-04-01", "0.20"),
        (account_id, "USD", "2028-04-01", "200.00"),
        (account_id, "IDR", "2028-04-02", "300.00"),
        (other["id"], "IDR", "2028-04-01", "400.00"),
    ):
        await _create(
            client,
            "transactions",
            account_id=tx_account,
            date=tx_date,
            description="Synthetic ledger entry",
            amount=amount,
            currency=currency,
        )
    deleted = await _create(
        client,
        "transactions",
        account_id=account_id,
        date="2028-04-01",
        description="Removed ledger entry",
        amount="500.00",
    )
    assert (await client.delete(f"/api/transactions/{deleted['id']}")).status_code == 200

    for template_account, currency, active, due_day, amount in (
        (account_id, "IDR", True, 1, "900.00"),
        (account_id, "IDR", True, 2, "-0.10"),
        (account_id, "IDR", True, 2, "-0.20"),
        (account_id, "IDR", False, 2, "600.00"),
        (account_id, "USD", True, 2, "700.00"),
        (other["id"], "IDR", True, 2, "800.00"),
    ):
        await _create(
            client,
            "recurring",
            account_id=template_account,
            description="Synthetic template",
            day_of_month=due_day,
            amount=amount,
            currency=currency,
            active=active,
        )

    before_ledger = (await client.get("/api/transactions")).json()
    before_recurring = (await client.get("/api/recurring")).json()
    endpoint = f"/api/forecast/accounts/{account_id}?as_of=2028-04-01"
    response = await client.get(endpoint)
    assert response.status_code == 200, response.text
    projection = response.json()
    assert Decimal(projection["opening_balance"]) == Decimal("100.45")
    assert projection["days"][0]["date"] == "2028-04-02"
    assert Decimal(projection["days"][0]["change"]) == Decimal("-0.30")
    assert Decimal(projection["days"][0]["closing_balance"]) == Decimal("100.15")
    assert projection["days"][-1]["date"] == "2028-05-01"
    assert Decimal(projection["days"][-1]["change"]) == Decimal("900.00")
    assert (await client.get(endpoint)).json() == projection
    assert (await client.get("/api/transactions")).json() == before_ledger
    assert (await client.get("/api/recurring")).json() == before_recurring


async def test_forecast_rolls_short_month_templates_back_then_resumes_normal_days(client):
    account = await _create(client, "accounts", name="Dollars", currency="USD")
    account_id = account["id"]
    for due_day, amount in ((28, "0.04"), (29, "0.02"), (30, "0.01"), (31, "-0.10")):
        await _create(
            client,
            "recurring",
            account_id=account_id,
            description="Synthetic template",
            day_of_month=due_day,
            amount=amount,
            currency="USD",
        )

    endpoint = f"/api/forecast/accounts/{account_id}"
    feb = (await client.get(f"{endpoint}?as_of=2027-02-27")).json()
    assert feb["currency"] == "USD"
    assert feb["days"][0]["date"] == "2027-02-28"
    assert Decimal(feb["days"][0]["change"]) == Decimal("-0.03")
    march = (await client.get(f"{endpoint}?as_of=2027-03-01")).json()
    assert Decimal(march["opening_balance"]) == 0
    assert [(entry["date"], Decimal(entry["change"])) for entry in march["days"][-4:]] == [
        ("2027-03-28", Decimal("0.04")),
        ("2027-03-29", Decimal("0.02")),
        ("2027-03-30", Decimal("0.01")),
        ("2027-03-31", Decimal("-0.10")),
    ]


async def test_forecast_is_scoped_to_selected_profile(client, monkeypatch, tmp_path):
    monkeypatch.setenv("REIGN_DATA_DIR", str(tmp_path))
    await _create(client, "profiles", slug="forecast-scope")
    headers = {"X-Reign-Profile": "forecast-scope"}
    selected = await _create(client, "accounts", name="Default", initial_balance="80.00")
    other_profile = await _create(
        client,
        "accounts",
        headers=headers,
        name="Separate profile",
        initial_balance="20.00",
    )
    default_only = await _create(client, "accounts", name="Default only")
    assert selected["id"] == other_profile["id"]
    await _create(
        client,
        "recurring",
        headers=headers,
        account_id=other_profile["id"],
        description="Other profile only",
        day_of_month=2,
        amount="-5.00",
    )

    endpoint = f"/api/forecast/accounts/{selected['id']}?as_of=2028-04-01"
    default_response = await client.get(endpoint)
    alternate_response = await client.get(endpoint, headers=headers)
    assert default_response.status_code == alternate_response.status_code == 200
    assert Decimal(default_response.json()["opening_balance"]) == Decimal("80.00")
    assert Decimal(alternate_response.json()["opening_balance"]) == Decimal("20.00")
    assert Decimal(default_response.json()["days"][0]["change"]) == 0
    assert Decimal(alternate_response.json()["days"][0]["change"]) == Decimal("-5.00")
    missing = await client.get(f"/api/forecast/accounts/{default_only['id']}", headers=headers)
    assert missing.status_code == 404


async def test_forecast_defaults_to_today_and_validates_snapshot_date(client):
    account = await _create(client, "accounts", name="No activity", initial_balance="42.00")
    endpoint = f"/api/forecast/accounts/{account['id']}"
    before = date.today()
    response = await client.get(endpoint)
    after = date.today()
    assert response.status_code == 200, response.text
    forecast = response.json()
    snapshot = date.fromisoformat(forecast["as_of"])
    assert snapshot in {before, after}
    assert forecast["days"][0]["date"] == (snapshot + timedelta(days=1)).isoformat()
    assert all(Decimal(day["closing_balance"]) == 42 for day in forecast["days"])
    for bad_date in ("2027-02-29", "9999-12-02"):
        assert (await client.get(f"{endpoint}?as_of={bad_date}")).status_code == 422

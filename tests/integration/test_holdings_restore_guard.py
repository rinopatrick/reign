"""Do not reassign or orphan retained holdings when a legacy restore replaces accounts."""

import json

import pytest
from httpx import ASGITransport, AsyncClient

from reign.api.app import app

HOLDINGS_RESTORE_CONFLICT = "Restore is unavailable for profiles with investment holdings"


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REIGN_DATA_DIR", str(tmp_path))
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as session:
        yield session


def profile(slug):
    return {"X-Reign-Profile": slug}


def legacy_backup():
    payload = {
        "version": 2,
        "accounts": [{"id": 87, "name": "Backup account", "type": "cash", "currency": "IDR"}],
        "categories": [],
        "transactions": [],
    }
    return {"file": ("legacy.json", json.dumps(payload).encode(), "application/json")}


async def create_account(client, slug, name):
    response = await client.post(
        "/api/accounts", json={"name": name, "type": "cash"}, headers=profile(slug)
    )
    assert response.status_code == 201
    return response.json()["id"]


async def add_holding(client, slug, account_id):
    response = await client.post(
        "/api/holdings",
        json={"symbol": "FIXTURE", "account_id": account_id, "units": 2, "current_price": 10},
        headers=profile(slug),
    )
    assert response.status_code == 201
    return response.json()


async def snapshot(client, slug):
    accounts = await client.get("/api/accounts", headers=profile(slug))
    holdings = await client.get("/api/holdings", headers=profile(slug))
    assert accounts.status_code == holdings.status_code == 200
    return accounts.json(), holdings.json()


async def test_legacy_restore_refuses_to_replace_accounts_with_existing_holdings(client, tmp_path):
    slug = "holdings-guard-restore"
    account = await create_account(client, slug, "Original holding account")
    original = await add_holding(client, slug, account)
    before = await snapshot(client, slug)
    assert before[1][0]["id"] == original["id"]

    response = await client.post("/api/restore", headers=profile(slug), files=legacy_backup())

    after = await snapshot(client, slug)
    assert response.status_code == 409, (response.text, before, after)
    assert response.json()["detail"].startswith(HOLDINGS_RESTORE_CONFLICT)
    assert after == before
    assert not list((tmp_path / "profiles" / slug / "backups").glob("reign_prerestore_*"))


async def test_profile_copy_does_not_replace_accounts_in_a_target_with_holdings(client, tmp_path):
    source = "holdings-guard-copy-source"
    target = "holdings-guard-copy-target"
    await create_account(client, source, "Source account")
    account = await create_account(client, target, "Destination holding account")
    await add_holding(client, target, account)
    before_target = await snapshot(client, target)
    before_source = await snapshot(client, source)

    response = await client.post(
        "/api/profiles/import", headers=profile(source), json={"slug": target}
    )

    after = await snapshot(client, target)
    assert response.status_code == 409, (response.text, before_target, after)
    assert response.json()["detail"].startswith(HOLDINGS_RESTORE_CONFLICT)
    assert after == before_target
    assert await snapshot(client, source) == before_source
    assert not list((tmp_path / "profiles" / target / "backups").glob("reign_prerestore_*"))


async def test_restore_with_no_holdings_in_target_is_unaffected_by_another_profile(client):
    protected = "holdings-guard-other"
    destination = "holdings-guard-empty"
    account = await create_account(client, protected, "Other profile holding account")
    await add_holding(client, protected, account)
    before = await snapshot(client, protected)
    await create_account(client, destination, "Existing destination account")

    response = await client.post(
        "/api/restore", headers=profile(destination), files=legacy_backup()
    )

    assert response.status_code == 200, response.text
    accounts, holdings = await snapshot(client, destination)
    assert [account["name"] for account in accounts] == ["Backup account"]
    assert holdings == []
    assert await snapshot(client, protected) == before

"""Synthetic end-to-end paid dividend recording, backup, and deletion guards."""

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from reign.adapters.database import Base
from reign.api.app import app
from reign.domain.models import Account, AppSetting, Holding, HoldingIncomeRecord
from reign.services import restore as restore_service
from reign.utils.seed import SCHEMA_VERSION, ensure_schema_version


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REIGN_DATA_DIR", str(tmp_path))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as session:
        yield session


async def _holding(client, profile, symbol):
    headers = {"X-Reign-Profile": profile}
    account = await client.post(
        "/api/accounts", headers=headers, json={"name": symbol, "type": "investment"}
    )
    assert account.status_code == 201, account.text
    aid = account.json()["id"]
    response = await client.post(
        "/api/holdings",
        headers=headers,
        json={"symbol": symbol, "account_id": aid, "units": "2", "current_price": "5"},
    )
    assert response.status_code == 201, response.text
    return headers, aid, response.json()


def _payload(amount="12.34567890", currency="USD"):
    return {"amount": amount, "currency": currency, "paid_on": "2026-12-18"}


async def _add(client, headers, holding_id, amount="12.34567890", currency="USD"):
    return await client.post(
        f"/api/holdings/{holding_id}/income", headers=headers, json=_payload(amount, currency)
    )


async def _backup(client, headers):
    response = await client.get("/api/backup", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _restore(client, headers, backup, **params):
    return await client.post(
        "/api/restore",
        headers=headers,
        params=params,
        files={"file": ("synthetic.json", json.dumps(backup).encode(), "application/json")},
    )


async def test_append_and_read_exact_income_without_changes_to_holdings_or_ledger(client):
    headers, _, holding = await _holding(client, "income-api-test", "FIXED")
    path = f"/api/holdings/{holding['id']}/income"
    for amount, currency in (("9999999999999999.99999999", "USD"), ("150.50", "IDR")):
        result = await _add(client, headers, holding["id"], amount, currency)
        assert result.status_code == 201, result.text
        assert result.json()["amount"] == amount
    assert (await _add(client, headers, holding["id"], 0.1)).status_code == 422

    response = await client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.json()["totals_by_currency"] == {
        "IDR": "150.50",
        "USD": "9999999999999999.99999999",
    }
    assert (
        await client.get(path, headers={"X-Reign-Profile": "income-unrelated"})
    ).status_code == 404
    assert (await client.get("/api/holdings", headers=headers)).json()[0] == holding
    assert (await client.get("/api/transactions", headers=headers)).json() == []


async def test_income_prevents_holding_account_and_legacy_restore_data_loss(client):
    headers, account, holding = await _holding(client, "income-guard-target", "GUARDED")
    path = f"/api/holdings/{holding['id']}/income"
    assert (await _add(client, headers, holding["id"])).status_code == 201
    legacy_headers, _, _ = await _holding(client, "income-guard-source", "LEGACY")
    legacy = await _backup(client, legacy_headers)
    assert legacy["version"] == 3
    assert "holding_income" not in legacy
    before = (await client.get(path, headers=headers)).json()

    assert (
        await client.delete(f"/api/holdings/{holding['id']}", headers=headers)
    ).status_code == 409
    assert (await client.delete(f"/api/accounts/{account}", headers=headers)).status_code == 409
    assert (await _restore(client, headers, legacy)).status_code == 409
    assert (await client.get(path, headers=headers)).json() == before
    assert (await client.get("/api/accounts", headers=headers)).json()[0]["id"] == account


async def test_v4_roundtrip_preserves_exact_amount_and_refuses_missing_income(client, tmp_path):
    source_headers, _, source = await _holding(client, "income-v4-source", "SOURCE")
    target_headers, _, target = await _holding(client, "income-v4-target", "TARGET")
    assert (await _add(client, source_headers, source["id"], "0.10000001")).status_code == 201
    assert (await _add(client, target_headers, target["id"], "2.00", "IDR")).status_code == 201
    backup = await _backup(client, source_headers)
    assert backup["version"] == 4
    assert backup["holding_income"][0]["amount"] == "0.10000001"
    before = await _backup(client, target_headers)

    incomplete = {key: value for key, value in backup.items() if key != "holding_income"}
    assert (await _restore(client, target_headers, incomplete)).status_code == 422
    assert await _backup(client, target_headers) == before
    preview = await _restore(client, target_headers, backup, dry_run="true")
    assert preview.status_code == 200, preview.text
    assert preview.json()["would_restore"]["holding_income"] == 1
    assert await _backup(client, target_headers) == before

    restore = await _restore(client, target_headers, backup)
    assert restore.status_code == 200, restore.text
    assert restore.json()["holding_income"] == 1
    after = await _backup(client, target_headers)
    assert after["holdings"][0]["symbol"] == "SOURCE"
    assert after["holding_income"][0]["holding_id"] == after["holdings"][0]["id"]
    assert after["holding_income"][0]["amount"] == "0.10000001"
    snapshots = list((tmp_path / "profiles/income-v4-target/backups").glob("reign_prerestore_*"))
    assert len(snapshots) == 1
    snapshot = json.loads(snapshots[0].read_text())
    assert snapshot["holding_income"] == before["holding_income"]


async def test_schema_v9_adds_income_table_without_rewriting_existing_holdings(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'v9.sqlite3'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync_conn: Base.metadata.create_all(
                    sync_conn,
                    tables=[t for t in Base.metadata.sorted_tables if t.name != "holding_income"],
                )
            )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            session.add(AppSetting(key="schema_version", value="9"))
            account = Account(name="Existing investment")
            session.add(account)
            await session.flush()
            session.add(Holding(symbol="EXISTING", account_id=account.id))
            await session.commit()
        async with factory() as session:
            assert await ensure_schema_version(session) == SCHEMA_VERSION
            assert (await session.scalars(select(Holding.symbol))).all() == ["EXISTING"]
            assert (await session.scalars(select(HoldingIncomeRecord))).all() == []
    finally:
        await engine.dispose()


async def test_v4_profile_copy_preserves_income_and_restore_failure_rolls_back(client, monkeypatch):
    source_headers, _, source = await _holding(client, "income-copy-source", "STOCK")
    assert (await _add(client, source_headers, source["id"], "5.12345678")).status_code == 201
    response = await client.post(
        "/api/profiles/import", headers=source_headers, json={"slug": "income-copy-target"}
    )
    assert response.status_code == 200, response.text
    target_headers = {"X-Reign-Profile": "income-copy-target"}
    before = await _backup(client, target_headers)
    assert before["version"] == 4
    assert before["holding_income"][0]["amount"] == "5.12345678"

    async def fail_before_recreating_investments(*args):
        msg = "fixture failure after wipe"
        raise RuntimeError(msg)

    monkeypatch.setattr(restore_service, "restore_investments", fail_before_recreating_investments)
    incoming = await _backup(client, source_headers)
    failure = await _restore(client, target_headers, incoming)
    assert failure.status_code == 422, failure.text
    assert await _backup(client, target_headers) == before

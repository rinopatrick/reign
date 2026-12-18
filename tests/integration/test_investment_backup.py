"""Exercise v3 investment backups using disposable profiles."""

import json
from datetime import datetime
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient

from reign.adapters.database import get_session_factory
from reign.api.app import app
from reign.api.routes import backup
from reign.domain.models import PriceAlert, PricePoint, PushSubscription

STAMP = datetime.fromisoformat("2026-12-01T10:12:34")


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REIGN_DATA_DIR", str(tmp_path))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as session:
        yield session


def _profile(slug):
    return {"X-Reign-Profile": slug}


async def _add_sample(client, slug, symbol):
    headers = _profile(slug)
    acc = await client.post(
        "/api/accounts", headers=headers, json={"name": symbol, "type": "investment"}
    )
    assert acc.status_code == 201, acc.text
    h = await client.post(
        "/api/holdings",
        headers=headers,
        json={
            "symbol": symbol,
            "account_id": acc.json()["id"],
            "units": "123.12345678",
            "cost_basis": "45.67",
            "current_price": "56.78",
            "currency": "USD",
            "alert_above": "50.50",
        },
    )
    assert h.status_code == 201, h.text
    hid = h.json()["id"]
    async with get_session_factory(slug)() as session:
        session.add_all(
            [
                PricePoint(holding_id=hid, price=Decimal("56.78"), currency="USD", at=STAMP),
                PriceAlert(
                    holding_id=hid,
                    price=Decimal("56.78"),
                    target=Decimal("50.50"),
                    currency="USD",
                    direction="above",
                    is_read=True,
                    at=STAMP,
                ),
                PushSubscription(
                    endpoint="device-only-fixture", p256dh="synthetic", auth="synthetic"
                ),
            ]
        )
        await session.commit()


async def _backup(client, slug):
    r = await client.get("/api/backup", headers=_profile(slug))
    assert r.status_code == 200, r.text
    assert "device-only-fixture" not in r.text
    return r.json()


def _document(payload):
    return {"file": ("synthetic.json", json.dumps(payload).encode(), "application/json")}


async def test_complete_roundtrip_remaps_accounts_and_history(client, tmp_path):
    source, target = "iv-full-source", "iv-full-target"
    await _add_sample(client, source, "FIXTURE")
    await _add_sample(client, target, "REPLACED")
    payload = await _backup(client, source)
    assert payload["version"] == 3
    assert payload["holdings"][0]["units"] == "123.12345678"
    assert payload["price_alerts"][0]["at"] == STAMP.isoformat()
    fixture_account = next(a for a in payload["accounts"] if a["name"] == "FIXTURE")
    fixture_account["id"] = 9087
    payload["holdings"][0]["account_id"] = 9087
    payload["holdings"][0]["id"] = 7031
    payload["price_points"][0]["holding_id"] = payload["price_alerts"][0]["holding_id"] = 7031

    dry_run = await client.post(
        "/api/restore?dry_run=true", headers=_profile(target), files=_document(payload)
    )
    assert dry_run.status_code == 200, dry_run.text
    assert dry_run.json()["would_restore"]["holdings"] == 1

    r = await client.post("/api/restore", headers=_profile(target), files=_document(payload))
    assert r.status_code == 200, r.text
    out = await _backup(client, target)
    assert len(out["holdings"]) == 1
    h = out["holdings"][0]
    assert h["symbol"] == "FIXTURE"
    assert h["account_id"] != 9087
    assert next(a["name"] for a in out["accounts"] if a["id"] == h["account_id"]) == "FIXTURE"
    assert h["id"] != 7031
    for section in ("price_points", "price_alerts"):
        assert out[section] == [
            {**payload[section][0], "id": out[section][0]["id"], "holding_id": h["id"]}
        ]

    (snapshot,) = (tmp_path / "profiles" / target / "backups").glob("reign_prerestore_*.json")
    assert json.loads(snapshot.read_text())["holdings"][0]["symbol"] == "REPLACED"


@pytest.mark.parametrize(
    ("section", "key", "bad_value"),
    [
        ("holdings", "account_id", 9001),
        ("price_alerts", "holding_id", 9001),
        ("holdings", "units", "NaN"),
    ],
)
async def test_invalid_bundle_rejected_without_changing_target(client, section, key, bad_value):
    slug = f"iv-invalid-{key.replace('_', '-')}"
    await _add_sample(client, slug, "SAFE")
    before = await _backup(client, slug)
    bad = await _backup(client, slug)
    bad[section][0][key] = bad_value
    for suffix in ("", "?dry_run=true"):
        r = await client.post(f"/api/restore{suffix}", headers=_profile(slug), files=_document(bad))
        assert r.status_code == 422, r.text
    assert await _backup(client, slug) == before


async def test_db_error_rolls_back_after_investments_were_wiped(client, monkeypatch):
    slug = "iv-roll-back"
    await _add_sample(client, slug, "SAFE")
    before = await _backup(client, slug)
    original_restore = backup.run_restore

    async def restore_and_fail(*args, **kwargs):
        await original_restore(*args, **kwargs)
        msg = "synthetic write failure"
        raise RuntimeError(msg)

    monkeypatch.setattr(backup, "run_restore", restore_and_fail)
    replacement = await _backup(client, slug)
    replacement["holdings"] = replacement["price_points"] = replacement["price_alerts"] = []
    r = await client.post("/api/restore", headers=_profile(slug), files=_document(replacement))
    assert r.status_code == 422, r.text
    assert await _backup(client, slug) == before


async def test_missing_v3_collection_never_means_empty(client):
    slug = "iv-missing-collection"
    await _add_sample(client, slug, "SAFE")
    before = await _backup(client, slug)
    bad = await _backup(client, slug)
    del bad["price_points"]
    r = await client.post("/api/restore", headers=_profile(slug), files=_document(bad))
    assert r.status_code == 422, r.text
    assert await _backup(client, slug) == before


async def test_profile_copy_includes_investments_in_new_destination(client):
    src, dest = "iv-copy-source", "iv-copy-destination"
    await _add_sample(client, src, "COPY")
    r = await client.post("/api/profiles/import", headers=_profile(src), json={"slug": dest})
    assert r.status_code == 200, r.text
    out = await _backup(client, dest)
    holding = out["holdings"][0]
    assert holding["symbol"] == "COPY"
    assert out["price_points"][0]["holding_id"] == holding["id"]
    assert out["price_alerts"][0]["holding_id"] == holding["id"]


async def test_roundtrip_preserves_existing_api_accepted_holding_fields(client):
    slug = "iv-existing-values"
    await _add_sample(client, slug, "SAFE")
    name = "Portfolio description " * 8
    before = await _backup(client, slug)
    hid = before["holdings"][0]["id"]
    updated = await client.put(
        f"/api/holdings/{hid}",
        headers=_profile(slug),
        json={"name": name, "cost_basis": "18014398509481984", "units": "10737418240"},
    )
    assert updated.status_code == 200, updated.text
    payload = await _backup(client, slug)
    original = payload["holdings"][0]
    assert original["name"] == name
    r = await client.post("/api/restore", headers=_profile(slug), files=_document(payload))
    assert r.status_code == 200, r.text
    restored = (await _backup(client, slug))["holdings"][0]
    assert restored["name"] == name
    assert restored["cost_basis"] == original["cost_basis"]
    assert restored["units"] == original["units"]

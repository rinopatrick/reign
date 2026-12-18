"""Reject unrecognized manual restore input before a snapshot or data replacement."""

import json

import pytest
from httpx import ASGITransport, AsyncClient

from reign.api.app import app


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _restore(client, payload, *, dry_run):
    return await client.post(
        "/api/restore",
        params={"dry_run": str(dry_run).lower()},
        files={"file": ("backup.json", json.dumps(payload), "application/json")},
    )


@pytest.mark.parametrize("dry_run", [True, False], ids=["preview", "commit"])
@pytest.mark.parametrize(
    "case",
    [
        "profile-export",
        "unknown-envelope",
        "no-accounts",
        "no-categories",
        "no-transactions",
        "wrong-core-type",
        "wrong-optional-type",
        "unsupported-version",
        "boolean-version",
    ],
)
async def test_reject_unrecognized_backup_without_mutation(
    client, tmp_path, monkeypatch, case, dry_run
):
    backup_dir = tmp_path / "backup-history"
    monkeypatch.setenv("REIGN_BACKUPS_DIR", str(backup_dir))
    created = await client.post(
        "/api/accounts",
        json={
            "name": "Restore format marker",
            "type": "cash",
            "currency": "IDR",
            "initial_balance": 0,
        },
    )
    assert created.status_code == 201
    created_tx = await client.post(
        "/api/transactions",
        json={
            "date": "2026-01-15",
            "amount": -1,
            "currency": "IDR",
            "description": "Restore fixture row",
            "account_id": created.json()["id"],
        },
    )
    assert created_tx.status_code == 201
    before = (await client.get("/api/backup")).json()
    core = {key: [] for key in ("accounts", "categories", "transactions")}
    if case == "profile-export":
        response = await client.get("/api/profiles/export")
        assert response.status_code == 200
        payload = response.json()
        assert payload["backup"]["transactions"] == before["transactions"]
    else:
        invalid = {
            "unknown-envelope": {"records": []},
            "no-accounts": {"categories": [], "transactions": []},
            "no-categories": {"accounts": [], "transactions": []},
            "no-transactions": {"accounts": [], "categories": []},
            "wrong-core-type": {**core, "accounts": {}},
            "wrong-optional-type": {**core, "splits": {}},
            "unsupported-version": {**core, "version": 99},
            "boolean-version": {**core, "version": True},
        }
        payload = invalid[case]

    rejected = await _restore(client, payload, dry_run=dry_run)
    assert rejected.status_code == 422
    assert (await client.get("/api/backup")).json() == before
    assert not backup_dir.exists(), "Validation must precede even creating a snapshot folder"


@pytest.mark.parametrize("version", [None, 1, 2], ids=["versionless", "v1", "v2"])
async def test_flat_core_backup_without_optional_fields_is_compatible(client, version):
    payload = {
        "accounts": [{"id": 51, "name": "Synthetic restore account", "type": "cash"}],
        "categories": [],
        "transactions": [
            {
                "id": 81,
                "date": "2026-01-15",
                "amount": -1,
                "description": "Synthetic restore transaction",
                "account_id": 51,
            },
        ],
    }
    if version is not None:
        payload["version"] = version
    preview = await _restore(client, payload, dry_run=True)
    assert preview.status_code == 200
    assert preview.json()["would_restore"]["transactions"] == 1
    restored = await _restore(client, payload, dry_run=False)
    assert restored.status_code == 200
    exported = (await client.get("/api/backup")).json()
    assert [a["name"] for a in exported["accounts"]] == ["Synthetic restore account"]
    assert [t["description"] for t in exported["transactions"]] == ["Synthetic restore transaction"]

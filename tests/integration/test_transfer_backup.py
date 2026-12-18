"""Integration: transfer + backup round-trip."""

import io
import json
from datetime import date, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert

from reign.adapters.database import AsyncSessionLocal
from reign.api.app import app
from reign.domain.models import Transaction


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_transfer_and_backup_roundtrip(client):
    r = await client.post(
        "/api/accounts",
        json={"name": "A", "type": "cash", "currency": "IDR", "initial_balance": 0},
    )
    assert r.status_code == 201
    acc_a = r.json()
    r = await client.post(
        "/api/accounts",
        json={"name": "B", "type": "checking", "currency": "IDR", "initial_balance": 0},
    )
    assert r.status_code == 201
    acc_b = r.json()

    today = datetime.now().strftime("%Y-%m-%d")
    r = await client.post(
        "/api/transactions/transfer",
        json={
            "from_account_id": acc_a["id"],
            "to_account_id": acc_b["id"],
            "amount": 100000,
            "currency": "IDR",
            "date": today,
        },
    )
    assert r.status_code == 201

    r = await client.get("/api/backup")
    assert r.status_code == 200
    data = r.json()
    assert any(a["name"] == "A" for a in data["accounts"])
    assert len(data["transactions"]) >= 2

    payload = json.dumps(data).encode()
    r = await client.post(
        "/api/restore", files={"file": ("backup.json", io.BytesIO(payload), "application/json")}
    )
    assert r.status_code == 200
    assert r.json()["transactions"] >= 2


@pytest.mark.asyncio
async def test_backup_roundtrip_includes_more_than_one_page(client):
    account_id = (await client.get("/api/accounts")).json()[0]["id"]
    count = 501
    names = [f"backup-row-{index}" for index in range(count)]
    async with AsyncSessionLocal() as session:
        await session.execute(
            insert(Transaction),
            [
                {
                    "account_id": account_id,
                    "date": date(2026, 4, 1),
                    "description": name,
                    "amount": -1,
                    "is_deleted": index == 0,
                }
                for index, name in enumerate(names)
            ],
        )
        await session.commit()

    exported = await client.get("/api/backup")
    assert exported.status_code == 200
    rows = exported.json()["transactions"]
    assert len(rows) == count
    assert [row["description"] for row in rows] == names[::-1]
    assert rows[-1]["is_deleted"] is True

    restored = await client.post(
        "/api/restore", files={"file": ("backup.json", exported.content, "application/json")}
    )
    assert restored.status_code == 200
    assert restored.json()["transactions"] == count
    after = (await client.get("/api/backup")).json()["transactions"]
    assert len(after) == count
    assert {row["description"]: row["is_deleted"] for row in after} == {
        name: index == 0 for index, name in enumerate(names)
    }


@pytest.mark.asyncio
async def test_import_preview_is_read_only(client):
    r = await client.get("/api/accounts")
    acc = r.json()[0]
    csv_body = "Tanggal,Keterangan,Mutasi\n15/04/2026,STARBUCKS JAKARTA,-75000\n"
    r = await client.post(
        "/api/transactions/import",
        params={"account_id": acc["id"], "dry_run": "true"},
        files={"file": ("bca.csv", io.BytesIO(csv_body.encode()), "text/csv")},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["format"] in ("bca", "generic")
    assert data["total"] == 1
    assert data["preview"][0]["description"] == "STARBUCKS JAKARTA"
    r = await client.get("/api/transactions?limit=100")
    assert all(t["description"] != "STARBUCKS JAKARTA" for t in r.json())


@pytest.mark.asyncio
async def test_import_same_file_twice_skips_duplicates(client):
    r = await client.get("/api/accounts")
    acc = r.json()[0]
    csv_body = "Tanggal,Keterangan,Mutasi\n15/04/2026,STARBUCKS JAKARTA,-75000\n"

    def files():
        return {"file": ("bca.csv", io.BytesIO(csv_body.encode()), "text/csv")}

    r = await client.post(
        "/api/transactions/import", params={"account_id": acc["id"]}, files=files()
    )
    assert r.status_code == 200
    assert r.json()["imported"] == 1
    before = len(
        [
            t
            for t in (await client.get("/api/transactions?limit=100")).json()
            if t["account_id"] == acc["id"]
        ]
    )
    r = await client.post(
        "/api/transactions/import", params={"account_id": acc["id"]}, files=files()
    )
    assert r.status_code == 200
    assert r.json()["imported"] == 0
    assert r.json()["skipped"] >= 1
    after = len(
        [
            t
            for t in (await client.get("/api/transactions?limit=100")).json()
            if t["account_id"] == acc["id"]
        ]
    )
    assert after == before


@pytest.mark.asyncio
async def test_import_two_files_sharing_one_row_dedupes(client):
    r = await client.get("/api/accounts")
    acc = r.json()[0]
    april = "Tanggal,Keterangan,Mutasi\n15/04/2026,STARBUCKS JAKARTA,-75000\n16/04/2026,GAJI APRIL,15000000\n"
    mei = "Tanggal,Keterangan,Mutasi\n16/04/2026,GAJI APRIL,15000000\n17/05/2026,STARBUCKS JAKARTA,-75000\n"
    r = await client.post(
        "/api/transactions/import",
        params={"account_id": acc["id"]},
        files={"file": ("april.csv", io.BytesIO(april.encode()), "text/csv")},
    )
    assert r.status_code == 200
    assert r.json()["imported"] == 2
    r = await client.post(
        "/api/transactions/import",
        params={"account_id": acc["id"]},
        files={"file": ("mei.csv", io.BytesIO(mei.encode()), "text/csv")},
    )
    assert r.status_code == 200
    assert r.json()["imported"] == 1
    assert r.json()["skipped"] == 1
    rows = [
        t
        for t in (await client.get("/api/transactions?limit=100")).json()
        if t["account_id"] == acc["id"]
    ]
    assert len([t for t in rows if t["description"] == "GAJI APRIL"]) == 1


@pytest.mark.asyncio
async def test_import_preview_shows_fee_category(client):
    r = await client.get("/api/accounts")
    acc = r.json()[0]
    csv_body = "Tanggal,Keterangan,Mutasi\n15/04/2026,BIAYA ADMIN,-10000\n"
    r = await client.post(
        "/api/transactions/import",
        params={"account_id": acc["id"], "dry_run": "true"},
        files={"file": ("bca.csv", io.BytesIO(csv_body.encode()), "text/csv")},
    )
    assert r.status_code == 200
    row = r.json()["preview"][0]
    assert row["description"] == "BIAYA ADMIN"
    assert row["category"] == "Admin Fee"


@pytest.mark.asyncio
async def test_import_same_bytes_different_filename_skips_all(client):
    r = await client.get("/api/accounts")
    acc = r.json()[0]
    csv_body = "Tanggal,Keterangan,Mutasi\n15/04/2026,STARBUCKS JAKARTA,-75000\n"
    first = {"file": ("april.csv", io.BytesIO(csv_body.encode()), "text/csv")}
    second = {"file": ("mei.csv", io.BytesIO(csv_body.encode()), "text/csv")}
    r = await client.post("/api/transactions/import", params={"account_id": acc["id"]}, files=first)
    assert r.status_code == 200
    assert r.json()["imported"] == 1
    r = await client.post(
        "/api/transactions/import", params={"account_id": acc["id"]}, files=second
    )
    assert r.status_code == 200
    assert r.json()["imported"] == 0
    assert r.json()["skipped"] == 1


@pytest.mark.asyncio
async def test_import_same_description_different_amount_imports(client):
    r = await client.get("/api/accounts")
    acc = r.json()[0]
    first = "Tanggal,Keterangan,Mutasi\n15/04/2026,STARBUCKS JAKARTA,-75000\n"
    second = "Tanggal,Keterangan,Mutasi\n15/04/2026,STARBUCKS JAKARTA,-80000\n"
    r = await client.post(
        "/api/transactions/import",
        params={"account_id": acc["id"]},
        files={"file": ("a.csv", io.BytesIO(first.encode()), "text/csv")},
    )
    assert r.status_code == 200
    assert r.json()["imported"] == 1
    r = await client.post(
        "/api/transactions/import",
        params={"account_id": acc["id"]},
        files={"file": ("b.csv", io.BytesIO(second.encode()), "text/csv")},
    )
    assert r.status_code == 200
    assert r.json()["imported"] == 1
    assert r.json()["skipped"] == 0

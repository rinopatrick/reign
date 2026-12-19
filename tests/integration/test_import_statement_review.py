"""Reviewed statement imports write only explicitly selected fresh rows."""

from asyncio import gather

import pytest
from httpx import ASGITransport, AsyncClient

from reign.api.app import app
from tests.integration.test_ofx_import import FOREIGN_STATEMENT

CSV = b"Tanggal,Keterangan,Mutasi\n15/04/2026,Keep,-12000\n16/04/2026,Exclude,45000\n"


@pytest.fixture
async def review_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def _account(client):
    return next(
        row["id"] for row in (await client.get("/api/accounts")).json() if row["name"] == "Cash"
    )


async def _request(client, account_id, **options):
    preview = options.pop("preview", False)
    revision = options.pop("revision", None)
    exclude = options.pop("exclude", None)
    body = options.pop("body", CSV)
    filename = options.pop("filename", "statement.csv")
    profile = options.pop("profile", "default")
    assert not options
    endpoint = (
        "/api/transactions/import-ofx" if filename.endswith(".qfx") else "/api/transactions/import"
    )
    data = {}
    if revision is not None:
        data["review_revision"] = revision
    if exclude is not None:
        data["exclude_rows"] = exclude
    return await client.post(
        endpoint,
        params={"account_id": account_id, "review": "true", "dry_run": str(preview).lower()},
        headers={"X-Reign-Profile": profile},
        files={"file": (filename, body)},
        data=data,
    )


async def test_statement_review_does_not_write_and_excludes_selected_row(review_client):
    client = review_client
    acc = await _account(client)
    before = (await client.get("/api/transactions")).json()
    preview = await _request(client, acc, preview=True)
    assert preview.status_code == 200
    result = preview.json()
    assert result["review_count"] == 2
    assert result["review_totals"] == {"IDR": "33000.00"}
    assert [row["row_index"] for row in result["preview"]] == [0, 1]
    assert [row["description"] for row in result["preview"]] == ["Keep", "Exclude"]
    assert (await client.get("/api/transactions")).json() == before

    reply = await _request(client, acc, revision=result["review_revision"], exclude="[1]")
    assert reply.status_code == 200
    assert (reply.json()["imported"], reply.json()["excluded"]) == (1, 1)
    rows = (await client.get("/api/transactions")).json()
    assert [(row["account_id"], row["description"], row["amount"]) for row in rows] == [
        (acc, "Keep", "-12000.00"),
    ]


async def test_statement_review_rejects_changed_file_account_profile_and_selection(review_client):
    client = review_client
    acc = await _account(client)
    alternate = await client.post("/api/accounts", json={"name": "Other account"})
    assert alternate.status_code == 201
    other_account = alternate.json()["id"]
    revision = (await _request(client, acc, preview=True)).json()["review_revision"]
    profile = "statement-review-test"
    assert (await client.post("/api/profiles", json={"slug": profile})).status_code == 201
    assert (
        await _request(client, acc, body=CSV.replace(b"Keep", b"Changed"), revision=revision)
    ).status_code == 409
    assert (await _request(client, other_account, revision=revision)).status_code == 409
    assert (await _request(client, acc, profile=profile, revision=revision)).status_code == 409
    assert (await _request(client, acc)).status_code == 409
    for exclude in ("[0,1]", "[1,1]", "[5]", "[-1]", "[true]", "broken"):
        assert (await _request(client, acc, revision=revision, exclude=exclude)).status_code == 422
    assert (await client.get("/api/transactions")).json() == []


async def test_statement_review_serializes_checked_revision_and_retains_qfx_currency(review_client):
    client = review_client
    acc = await _account(client)
    params = {"body": FOREIGN_STATEMENT, "filename": "stmt.qfx"}
    response = await _request(client, acc, preview=True, **params)
    assert response.status_code == 200
    result = response.json()
    assert result["review_totals"] == {"USD": "238.25"}
    first, second = await gather(
        _request(client, acc, revision=result["review_revision"], exclude="[1]", **params),
        _request(client, acc, revision=result["review_revision"], exclude="[1]", **params),
    )
    assert sorted((first.status_code, second.status_code)) == [200, 409]
    rows = (await client.get("/api/transactions")).json()
    assert len(rows) == 1 and rows[0]["currency"] == "USD" and rows[0]["amount"] == "-12.50"


async def test_statement_review_large_statement_requires_explicit_bulk_confirmation(review_client):
    client = review_client
    acc = await _account(client)
    csv = b"Tanggal,Keterangan,Mutasi\n" + b"".join(
        f"15/04/2026,Distinct {i},1000\n".encode() for i in range(201)
    )
    result = (await _request(client, acc, preview=True, body=csv)).json()
    assert result["review_bulk_only"] is True
    assert result["review_count"] == 201 and len(result["preview"]) == 10
    assert result["review_totals"] == {"IDR": "201000.00"}
    revision = result["review_revision"]
    assert (
        await _request(client, acc, revision=revision, exclude="[0]", body=csv)
    ).status_code == 422
    assert (await client.get("/api/transactions")).json() == []
    commit = await _request(client, acc, revision=revision, body=csv)
    assert (commit.status_code, commit.json()["imported"]) == (200, 201)


@pytest.mark.parametrize("amount", [b"9999999999999999", b'"1,001"'])
async def test_statement_review_rejects_amounts_it_cannot_display_and_store_safely(
    review_client, amount
):
    client = review_client
    acc = await _account(client)
    body = b"Tanggal,Keterangan,Mutasi\n15/04/2026,Unsupported amount," + amount + b"\n"
    response = await _request(client, acc, preview=True, body=body)
    assert response.status_code == 422
    assert (await client.get("/api/transactions")).json() == []

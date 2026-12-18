"""Tests: OFX/QFX parser + import/preview routes."""

from asyncio import gather
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient

from reign.api.app import app
from reign.exceptions import CSVParseError
from reign.services.ofx_parser import parse_ofx

OFX_SAMPLE = b"""OFXHEADER:100
DATA:OFXSGML
VERSION:102
SECURITY:NONE
ENCODING:USASCII
CHARSET:1252
COMPRESSION:NONE
OLDFILEUID:NONE
NEWFILEUID:NONE

<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS>
<BANKACCTFROM><BANKID>001</BANKID><ACCTID>123</ACCTID><ACCTTYPE>CHECKING</ACCTTYPE></BANKACCTFROM>
<BANKTRANLIST><DTSTART>20260101</DTSTART><DTEND>20260430</DTEND>
<STMTTRN><TRNTYPE>DEBIT</TRNTYPE><DTPOSTED>20260415</DTPOSTED><TRNAMT>-75000</TRNAMT><FITID>1</FITID><NAME>STARBUCKS</NAME></STMTTRN>
<STMTTRN><TRNTYPE>CREDIT</TRNTYPE><DTPOSTED>20260416</DTPOSTED><TRNAMT>15000000</TRNAMT><FITID>2</FITID><NAME>SALARY</NAME></STMTTRN>
</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""


def test_parse_ofx():
    fmt, rows = parse_ofx(OFX_SAMPLE)
    assert fmt == "ofx"
    assert len(rows) == 2
    assert rows[0]["description"] == "STARBUCKS"
    assert rows[1]["amount"] > 0
    assert {row["currency"] for row in rows} == {"IDR"}


FOREIGN_STATEMENT = (
    OFX_SAMPLE.replace(b"<BANKACCTFROM>", b"<CURDEF>USD</CURDEF><BANKACCTFROM>")
    .replace(b"<TRNAMT>-75000", b"<TRNAMT>-12.50")
    .replace(b"<TRNAMT>15000000", b"<TRNAMT>250.75")
)


def test_parse_ofx_preserves_statement_currency():
    _, rows = parse_ofx(FOREIGN_STATEMENT)
    assert {row["currency"] for row in rows} == {"USD"}
    assert [row["amount"] for row in rows] == [Decimal("-12.50"), Decimal("250.75")]


def test_parse_ofx_invalid_raises():
    with pytest.raises(CSVParseError):
        parse_ofx(b"not an ofx file")


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_ofx_preview_and_import(client):
    r = await client.get("/api/accounts")
    acc = next(a for a in r.json() if a["name"] == "Cash")
    r = await client.post(
        f"/api/transactions/import-ofx?account_id={acc['id']}&dry_run=true",
        files={"file": ("stmt.ofx", OFX_SAMPLE, "application/x-ofx")},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["format"] == "ofx"
    assert data["total"] == 2
    assert data["imported"] == 0
    r = await client.post(
        f"/api/transactions/import-ofx?account_id={acc['id']}",
        files={"file": ("stmt.ofx", OFX_SAMPLE, "application/x-ofx")},
    )
    assert r.status_code == 200
    assert r.json()["imported"] == 2


@pytest.mark.asyncio
async def test_ofx_rejects_non_ofx(client):
    r = await client.post(
        "/api/transactions/import-ofx?account_id=1",
        files={"file": ("x.csv", b"a,b\n1,2", "text/csv")},
    )
    assert r.status_code == 400


async def _upload_statement(client, content=OFX_SAMPLE, filename="stmt.ofx", **params):
    if "account_id" not in params:
        accounts = (await client.get("/api/accounts")).json()
        params["account_id"] = next(
            account["id"] for account in accounts if account["name"] == "Cash"
        )
    response = await client.post(
        "/api/transactions/import-ofx",
        params=params,
        files={"file": (filename, content, "application/x-ofx")},
    )
    assert response.status_code == 200
    return response.json()


async def test_ofx_reimport_does_not_change_ledger(client):
    first = await _upload_statement(client)
    assert (first["imported"], first["skipped"]) == (2, 0)
    before = (await client.get("/api/transactions")).json()

    preview = await _upload_statement(client, dry_run="true")
    assert preview["imported"] == 0
    assert preview["total"] == 2
    assert preview["preview"] == []
    repeated = await _upload_statement(client, filename="renamed.qfx")
    assert (repeated["imported"], repeated["skipped"]) == (0, 2)

    after = (await client.get("/api/transactions")).json()
    assert after == before


async def test_ofx_skips_repeated_fitid_but_keeps_distinct_equal_purchases(client):
    first_line = next(line for line in OFX_SAMPLE.splitlines() if b"<FITID>1" in line)
    same_purchase_new_id = first_line.replace(b"<FITID>1", b"<FITID>3")
    overlap = OFX_SAMPLE.replace(first_line, b"\n".join((first_line, same_purchase_new_id)))
    assert (await _upload_statement(client))["imported"] == 2

    # An overlapping statement has two seen IDs and one new equal-valued purchase.
    preview = await _upload_statement(client, content=overlap, dry_run="true")
    assert len(preview["preview"]) == 1
    result = await _upload_statement(client, content=overlap)
    assert (result["imported"], result["skipped"]) == (1, 2)
    ledger = (await client.get("/api/transactions")).json()
    assert sum(row["description"] == "STARBUCKS" for row in ledger) == 2


async def test_ofx_identical_id_twice_in_one_upload_skips_second(client):
    first_line = next(line for line in OFX_SAMPLE.splitlines() if b"<FITID>1" in line)
    repeated = OFX_SAMPLE.replace(first_line, b"\n".join((first_line, first_line)))
    result = await _upload_statement(client, content=repeated)
    assert (result["imported"], result["skipped"]) == (2, 1)


async def test_ofx_fitid_is_scoped_to_source_and_destination_accounts(client):
    await _upload_statement(client)
    other_source = OFX_SAMPLE.replace(b"<ACCTID>123", b"<ACCTID>456")
    other_bank = OFX_SAMPLE.replace(b"<BANKID>001", b"<BANKID>002")
    assert (await _upload_statement(client, content=other_source))["imported"] == 2
    assert (await _upload_statement(client, content=other_bank))["imported"] == 2

    response = await client.post("/api/accounts", json={"name": "Another cash account"})
    assert response.status_code == 201
    assert (await _upload_statement(client, account_id=response.json()["id"]))["imported"] == 2


async def test_ofx_whitespace_fitid_has_no_dedupe_identity(client):
    statement = OFX_SAMPLE.replace(b"<FITID>1</FITID>", b"<FITID> </FITID>")
    assert (await _upload_statement(client, content=statement))["imported"] == 2
    repeat = await _upload_statement(client, content=statement)
    assert (repeat["imported"], repeat["skipped"]) == (1, 1)
    ledger = (await client.get("/api/transactions")).json()
    assert sum(row["description"] == "STARBUCKS" for row in ledger) == 2


async def test_ofx_concurrent_imports_do_not_double_count(client):
    accounts = (await client.get("/api/accounts")).json()
    account_id = next(account["id"] for account in accounts if account["name"] == "Cash")
    results = await gather(
        _upload_statement(client, account_id=account_id),
        _upload_statement(client, account_id=account_id),
    )
    assert sorted((result["imported"], result["skipped"]) for result in results) == [(0, 2), (2, 0)]


@pytest.mark.parametrize("filename", ["statement.ofx", "statement.QFX"])
async def test_ofx_foreign_currency_preview_and_commit_do_not_convert(client, filename):
    # Account currency is the default for the account, not a restriction on ledger rows.
    response = await client.post(
        "/api/accounts", json={"name": "Fixture wallet", "currency": "IDR"}
    )
    assert response.status_code == 201
    account_id = response.json()["id"]
    params = {"account_id": account_id}
    before = await client.get("/api/transactions", params=params)
    assert before.json() == []

    draft = await _upload_statement(
        client, content=FOREIGN_STATEMENT, filename=filename, **params, dry_run="true"
    )
    assert draft["imported"] == 0
    assert {row["currency"] for row in draft["preview"]} == {"USD"}
    assert {Decimal(row["amount"]) for row in draft["preview"]} == {
        Decimal("-12.50"),
        Decimal("250.75"),
    }
    assert (await client.get("/api/transactions", params=params)).json() == []

    result = await _upload_statement(client, content=FOREIGN_STATEMENT, filename=filename, **params)
    assert (result["imported"], result["skipped"]) == (2, 0)
    ledger = (await client.get("/api/transactions", params=params)).json()
    assert {row["currency"] for row in ledger} == {"USD"}
    assert {row["account_id"] for row in ledger} == {account_id}
    assert {Decimal(row["amount"]) for row in ledger} == {
        Decimal("-12.50"),
        Decimal("250.75"),
    }


@pytest.mark.parametrize("dry_run", [True, False])
async def test_multi_account_ofx_is_rejected_without_importing_first_account(client, dry_run):
    begin = OFX_SAMPLE.index(b"<STMTRS>")
    end = OFX_SAMPLE.index(b"</STMTRS>") + len(b"</STMTRS>")
    second_statement = OFX_SAMPLE[begin:end].replace(b"<ACCTID>123", b"<ACCTID>456")
    payload = OFX_SAMPLE[:end] + b"</STMTTRNRS><STMTTRNRS>" + second_statement + OFX_SAMPLE[end:]
    accounts = (await client.get("/api/accounts")).json()
    account_id = next(account["id"] for account in accounts if account["name"] == "Cash")

    response = await client.post(
        "/api/transactions/import-ofx",
        params={"account_id": account_id, "dry_run": str(dry_run).lower()},
        files={"file": ("combined.ofx", payload, "application/x-ofx")},
    )

    assert response.status_code == 422
    assert "multiple accounts" in response.json()["detail"]
    assert (await client.get("/api/transactions")).json() == []

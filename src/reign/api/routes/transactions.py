"""Transaction API routes."""

import csv
import hashlib
import io
import json
from datetime import date as date_cls

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from reign.adapters.database import validate_slug
from reign.adapters.repository import (
    AccountRepository,
    CategoryRepository,
    TransactionListFilter,
    TransactionRepository,
)
from reign.api.routes.profiles import profile_session
from reign.api.routes.reports import bump_sankey_cache
from reign.api.schemas import (
    BulkIds,
    BulkUpdate,
    CSVImportResponse,
    ReconcileResult,
    TransactionCreate,
    TransactionListParams,
    TransactionOut,
    TransferCreate,
)
from reign.config import settings
from reign.domain.models import Transaction, TransactionSplit
from reign.exceptions import CSVParseError, NotFoundError
from reign.services.categorizer import categorize_transactions
from reign.services.csv_parser import parse_csv
from reign.services.ofx_parser import parse_ofx
from reign.services.reconcile import reconcile_statement
from reign.services.uploads import read_limited_upload

router = APIRouter()


def _bump_sankey(request: Request) -> None:
    """Invalidate the profile's Sankey cache after a transaction mutation."""
    bump_sankey_cache(validate_slug(request.headers.get("x-reign-profile", "") or "default"))


MAX_RECONCILE_TOLERANCE_DAYS = 30


@router.get("", response_model=list[TransactionOut])
async def list_transactions(
    params: TransactionListParams = Depends(),
    session: AsyncSession = Depends(profile_session),
):
    repo = TransactionRepository(session)
    filters = TransactionListFilter(
        account_id=params.account_id,
        category_id=params.category_id,
        start_date=params.start_date,
        end_date=params.end_date,
        q=params.q,
        tag=params.tag,
        limit=params.limit,
        offset=params.offset,
        after_id=params.after_id,
    )
    return await repo.list(filters)


@router.post("", response_model=TransactionOut, status_code=201)
async def create_transaction(
    data: TransactionCreate,
    request: Request,
    session: AsyncSession = Depends(profile_session),
):
    try:
        await AccountRepository(session).get(data.account_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    repo = TransactionRepository(session)
    tx = Transaction(**{k: v for k, v in data.model_dump().items() if k != "splits"})
    splits = None
    if data.splits:
        splits = [
            TransactionSplit(
                category_id=s.category_id,
                amount=s.amount,
                description=s.description,
            )
            for s in data.splits
        ]
    out = await repo.create(tx, splits=splits)
    _bump_sankey(request)
    return out


@router.get("/{transaction_id}", response_model=TransactionOut)
async def get_transaction(transaction_id: int, session: AsyncSession = Depends(profile_session)):
    result = await session.execute(
        select(Transaction)
        .options(
            selectinload(Transaction.category),
            selectinload(Transaction.splits).selectinload(TransactionSplit.category),
        )
        .where(Transaction.id == transaction_id)
    )
    tx = result.scalar_one_or_none()
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return tx


@router.put("/{transaction_id}", response_model=TransactionOut)
async def update_transaction(
    transaction_id: int,
    data: TransactionCreate,
    request: Request,
    session: AsyncSession = Depends(profile_session),
):
    try:
        await AccountRepository(session).get(data.account_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    repo = TransactionRepository(session)
    update_data = {k: v for k, v in data.model_dump().items() if k != "splits"}
    splits = None
    if data.splits is not None:
        splits = [
            TransactionSplit(
                category_id=s.category_id,
                amount=s.amount,
                description=s.description,
            )
            for s in data.splits
        ]
    try:
        out = await repo.update(transaction_id, update_data, splits=splits)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    _bump_sankey(request)
    return out


@router.post("/transfer", status_code=201)
async def create_transfer(
    data: TransferCreate,
    request: Request,
    session: AsyncSession = Depends(profile_session),
):
    """Create a transfer between two accounts."""
    if data.from_account_id == data.to_account_id:
        raise HTTPException(status_code=400, detail="Transfer accounts must differ")
    try:
        await AccountRepository(session).get(data.from_account_id)
        await AccountRepository(session).get(data.to_account_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    repo = TransactionRepository(session)
    from_tx = Transaction(
        date=data.date,
        description=data.description or f"Transfer to account {data.to_account_id}",
        amount=-abs(data.amount),
        currency=data.currency,
        account_id=data.from_account_id,
        transaction_type="transfer",
        tags="transfer",
    )
    to_tx = Transaction(
        date=data.date,
        description=data.description or f"Transfer from account {data.from_account_id}",
        amount=abs(data.amount),
        currency=data.currency,
        account_id=data.to_account_id,
        transaction_type="transfer",
        tags="transfer",
    )
    from_tx, to_tx = await repo.create_transfer(from_tx, to_tx)
    _bump_sankey(request)
    return {
        "message": "Transfer created",
        "from_transaction": TransactionOut.model_validate(from_tx),
        "to_transaction": TransactionOut.model_validate(to_tx),
    }


@router.delete("/{transaction_id}")
async def delete_transaction(
    transaction_id: int,
    request: Request,
    session: AsyncSession = Depends(profile_session),
):
    repo = TransactionRepository(session)
    try:
        await repo.delete(transaction_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    _bump_sankey(request)
    return {"message": "Transaction deleted"}


@router.post("/bulk-delete")
async def bulk_delete(
    data: BulkIds, request: Request, session: AsyncSession = Depends(profile_session)
):
    repo = TransactionRepository(session)
    await repo.bulk_delete(data.ids)
    _bump_sankey(request)
    return {"message": f"Deleted {len(data.ids)} transactions"}


@router.post("/bulk-reconcile")
async def bulk_reconcile(
    data: BulkIds, request: Request, session: AsyncSession = Depends(profile_session)
):
    repo = TransactionRepository(session)
    await repo.bulk_reconcile(data.ids)
    _bump_sankey(request)
    return {"message": f"Reconciled {len(data.ids)} transactions"}


@router.post("/reconcile-statement", response_model=ReconcileResult)
async def reconcile_statement_upload(
    account_id: int,
    file: UploadFile = File(...),
    *,
    tolerance_days: int = 2,
    auto_mark: bool = False,
    session: AsyncSession = Depends(profile_session),
):
    """Match an uploaded statement (CSV/OFX/QFX) against ledger transactions."""
    name = (file.filename or "").lower()
    if not (name.endswith(".csv") or name.endswith((".ofx", ".qfx"))):
        raise HTTPException(status_code=400, detail="File must be CSV, OFX, or QFX")
    if name.endswith(".csv") and not file.filename:
        raise HTTPException(status_code=400, detail="File must have a name")
    if file.size is not None and file.size > settings.max_csv_bytes:
        raise HTTPException(status_code=413, detail="Statement too large (max 5MB)")
    try:
        await AccountRepository(session).get(account_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    if tolerance_days < 0 or tolerance_days > MAX_RECONCILE_TOLERANCE_DAYS:
        raise HTTPException(status_code=400, detail="tolerance_days must be 0-30")
    content = await read_limited_upload(file, settings.max_csv_bytes, "Statement")
    try:
        if name.endswith((".ofx", ".qfx")):
            _, parsed = parse_ofx(bytes(content))
        else:
            _, parsed = parse_csv(content)
    except CSVParseError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    result = await reconcile_statement(
        session,
        account_id=account_id,
        statement_rows=parsed,
        tolerance_days=tolerance_days,
        auto_mark=auto_mark,
    )
    return result


@router.post("/bulk-update")
async def bulk_update(data: BulkUpdate, session: AsyncSession = Depends(profile_session)):
    repo = TransactionRepository(session)
    if data.category_id is not None:
        try:
            await CategoryRepository(session).get(data.category_id)
        except NotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
    await repo.bulk_update(data.ids, category_id=data.category_id, date=data.date)
    return {"message": f"Updated {len(data.ids)} transactions"}


@router.post("/import", response_model=CSVImportResponse)
async def import_csv(
    account_id: int,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(profile_session),
    *,
    dry_run: bool = False,
):
    """Upload a bank CSV and auto-import transactions."""
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="File must be a CSV")
    if file.size is not None and file.size > settings.max_csv_bytes:
        raise HTTPException(status_code=413, detail="CSV too large (max 5MB)")
    try:
        await AccountRepository(session).get(account_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    content = await read_limited_upload(file, settings.max_csv_bytes, "CSV")
    try:
        fmt, parsed = parse_csv(content)
    except CSVParseError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    return await _finish_statement_import(session, account_id, fmt, parsed, dry_run=dry_run)


def _statement_fingerprint(account_id: int, date_val, description: str, amount) -> str:
    """Stable identity for one statement row, used for import dedupe."""
    raw = f"{account_id}|{date_val}|{description.strip().lower()}|{amount}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:64]


def _build_transactions(parsed: list[dict], account_id: int) -> list[Transaction]:
    transactions: list[Transaction] = []
    for item in parsed:
        date_val = item["date"]
        if isinstance(date_val, str):
            date_val = date_cls.fromisoformat(date_val)
        if "external_id" in item:
            # OFX rows with no usable bank ID have no safe dedupe key.
            external_id = item["external_id"]
        else:
            external_id = _statement_fingerprint(
                account_id, date_val, item["description"], item["amount"]
            )
        transactions.append(
            Transaction(
                date=date_val,
                description=item["description"],
                amount=item["amount"],
                currency=item.get("currency", "IDR"),
                account_id=account_id,
                external_id=external_id,
            )
        )
    return transactions


@router.post("/import-ofx", response_model=CSVImportResponse)
async def import_ofx(
    account_id: int,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(profile_session),
    *,
    dry_run: bool = False,
):
    """Upload an OFX/QFX bank file and auto-import transactions."""
    if not file.filename or not file.filename.lower().endswith((".ofx", ".qfx")):
        raise HTTPException(status_code=400, detail="File must be OFX or QFX")
    if file.size is not None and file.size > settings.max_csv_bytes:
        raise HTTPException(status_code=413, detail="OFX too large (max 5MB)")
    try:
        await AccountRepository(session).get(account_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    content = await read_limited_upload(file, settings.max_csv_bytes, "OFX")
    try:
        fmt, parsed = parse_ofx(bytes(content))
    except CSVParseError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return await _finish_statement_import(session, account_id, fmt, parsed, dry_run=dry_run)


async def _finish_statement_import(
    session: AsyncSession, account_id: int, fmt: str, parsed: list[dict], *, dry_run: bool
) -> CSVImportResponse:
    """Preview or commit a bank statement while preserving format-specific identity rules."""
    transactions = _build_transactions(parsed, account_id)
    repo = TransactionRepository(session)
    if not dry_run:
        # Serialize the lookup and insert so concurrent uploads cannot both add a seen key.
        await session.execute(text("BEGIN IMMEDIATE"))
    seen = await repo.existing_external_ids(
        account_id, list({t.external_id for t in transactions if t.external_id})
    )
    fresh = []
    for transaction in transactions:
        if transaction.external_id:
            if transaction.external_id in seen:
                continue
            if fmt == "ofx":
                # Unlike a bank FITID, a CSV fingerprint can represent two real purchases
                # within the same statement. Keep the legacy CSV behavior for such rows.
                seen.add(transaction.external_id)
        fresh.append(transaction)
    skipped = len(transactions) - len(fresh)

    if dry_run:
        await categorize_transactions(session, fresh)
        cats = {c.id: c.name for c in await CategoryRepository(session).list()}
        return CSVImportResponse(
            imported=0,
            skipped=skipped if fmt == "ofx" else len(transactions),
            message=f"Would import {len(fresh)} transactions from {fmt} format.",
            preview=[
                {
                    "date": str(t.date),
                    "description": t.description,
                    "amount": str(t.amount),
                    "currency": t.currency,
                    "category": cats.get(t.category_id),
                }
                for t in fresh[:10]
            ],
            format=fmt,
            total=len(transactions),
        )
    if fresh:
        await categorize_transactions(session, fresh)
        await repo.create_many(fresh)
    return CSVImportResponse(
        imported=len(fresh),
        skipped=skipped,
        message=f"Imported {len(fresh)} transactions from {fmt} format.",
    )


@router.get("/export/csv")
async def export_csv(
    account_id: int | None = None,
    start_date: date_cls | None = None,
    end_date: date_cls | None = None,
    session: AsyncSession = Depends(profile_session),
):
    """Export transactions as CSV."""
    repo = TransactionRepository(session)
    filters = TransactionListFilter(
        account_id=account_id, start_date=start_date, end_date=end_date, limit=2000
    )
    txs = await repo.list(filters)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "date",
            "description",
            "amount",
            "currency",
            "category",
            "tags",
            "transaction_type",
            "account_id",
        ]
    )
    for tx in txs:
        writer.writerow(
            [
                tx.date.isoformat(),
                tx.description,
                str(tx.amount),
                tx.currency,
                tx.category.name if tx.category else "",
                tx.tags or "",
                tx.transaction_type,
                tx.account_id,
            ]
        )
    output.seek(0)
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode("utf-8")),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=transactions.csv"},
    )


@router.get("/export/json")
async def export_json(
    account_id: int | None = None,
    start_date: date_cls | None = None,
    end_date: date_cls | None = None,
    session: AsyncSession = Depends(profile_session),
):
    """Export transactions as JSON."""
    repo = TransactionRepository(session)
    filters = TransactionListFilter(
        account_id=account_id, start_date=start_date, end_date=end_date, limit=2000
    )
    txs = await repo.list(filters)
    data = [
        {
            "id": tx.id,
            "date": tx.date.isoformat(),
            "description": tx.description,
            "amount": str(tx.amount),
            "currency": tx.currency,
            "category": tx.category.name if tx.category else None,
            "tags": tx.tags or "",
            "transaction_type": tx.transaction_type,
            "account_id": tx.account_id,
            "is_reconciled": tx.is_reconciled,
        }
        for tx in txs
    ]
    return StreamingResponse(
        io.BytesIO(json.dumps(data, indent=2).encode("utf-8")),
        media_type="application/json",
        headers={"Content-Disposition": "attachment; filename=transactions.json"},
    )

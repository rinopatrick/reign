"""Portable investment records for the version 3 backup document."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from reign.domain.enums import Currency
from reign.domain.models import Holding, PriceAlert, PricePoint

BACKUP_VERSION = 3
LEGACY_VERSIONS = (1, 2)
LEDGER_SECTIONS = (
    "accounts",
    "categories",
    "transactions",
    "splits",
    "budgets",
    "goals",
    "recurring",
)
TABLES = {"holdings": Holding, "price_points": PricePoint, "price_alerts": PriceAlert}


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(strict=True, gt=0)


class _Holding(_Row):
    account_id: int = Field(strict=True, gt=0)
    symbol: str = Field(min_length=1, max_length=20)
    # SQLite stores legacy values accepted by the holdings API; do not truncate them.
    name: str | None
    units: Decimal
    cost_basis: Decimal
    current_price: Decimal
    currency: Currency
    alert_above: Decimal | None
    alert_below: Decimal | None


class _PricePoint(_Row):
    holding_id: int = Field(strict=True, gt=0)
    price: Decimal
    currency: Currency
    at: datetime


class _PriceAlert(_PricePoint):
    direction: Literal["above", "below"]
    target: Decimal
    is_read: bool = Field(strict=True)


class InvestmentBundle(BaseModel):
    holdings: list[_Holding]
    price_points: list[_PricePoint]
    price_alerts: list[_PriceAlert]


def _row_ids(rows: list) -> set[int]:
    refs = {row.id for row in rows}
    if len(refs) != len(rows):
        raise HTTPException(status_code=422, detail="Duplicate investment backup ID")
    return refs


def load_investment_bundle(data: dict) -> InvestmentBundle | None:
    """Return a validated v3 bundle; old backups have no investment data."""
    version = data.get("version", 1)
    if not isinstance(version, int) or isinstance(version, bool):
        raise HTTPException(status_code=422, detail="Invalid backup version")
    if version in LEGACY_VERSIONS and not any(key in data for key in TABLES):
        return None
    if version != BACKUP_VERSION:
        raise HTTPException(status_code=422, detail="Unsupported backup version")
    try:
        investments = InvestmentBundle.model_validate({name: data.get(name) for name in TABLES})
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid investment backup data") from exc

    if not all(isinstance(data.get(key), list) for key in LEDGER_SECTIONS):
        raise HTTPException(status_code=422, detail="Missing or invalid backup ledger collection")
    accounts = data["accounts"]
    account_ids = {
        account_id
        for row in accounts
        if isinstance(row, dict)
        and isinstance(account_id := row.get("id"), int)
        and not isinstance(account_id, bool)
        and account_id > 0
    }
    if len(account_ids) != len(accounts):
        raise HTTPException(status_code=422, detail="Invalid or duplicate backup account ID")
    if any(row.account_id not in account_ids for row in investments.holdings):
        raise HTTPException(status_code=422, detail="Investment references unknown backup account")
    holding_ids = _row_ids(investments.holdings)
    for entries in (investments.price_points, investments.price_alerts):
        _row_ids(entries)
        if any(row.holding_id not in holding_ids for row in entries):
            raise HTTPException(
                status_code=422, detail="Investment history references unknown holding"
            )
    return investments


def _portable_value(value):
    return value.isoformat() if isinstance(value, datetime) else value


async def collect_investments(session: AsyncSession) -> dict:
    """Export only defined record fields, never device subscriptions."""
    sections = {}
    for key, schema in (
        ("holdings", _Holding),
        ("price_points", _PricePoint),
        ("price_alerts", _PriceAlert),
    ):
        model = TABLES[key]
        rows = (await session.scalars(select(model).order_by(model.id))).all()
        sections[key] = [
            {name: _portable_value(getattr(row, name)) for name in schema.model_fields}
            for row in rows
        ]
    return sections


async def wipe_investments(session: AsyncSession) -> None:
    for model in (PriceAlert, PricePoint, Holding):
        await session.execute(delete(model))


async def restore_investments(
    session: AsyncSession, bundle: InvestmentBundle, account_ids: dict
) -> None:
    holding_ids = {}
    for item in bundle.holdings:
        holding = Holding(
            **item.model_dump(exclude={"id", "account_id"}), account_id=account_ids[item.account_id]
        )
        session.add(holding)
        await session.flush()
        holding_ids[item.id] = holding.id

    for model, records in ((PricePoint, bundle.price_points), (PriceAlert, bundle.price_alerts)):
        session.add_all(
            [
                model(
                    **item.model_dump(exclude={"id", "holding_id"}),
                    holding_id=holding_ids[item.holding_id],
                )
                for item in records
            ]
        )

"""Append and read paid dividends without posting cash or changing holdings."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from reign.api.routes.profiles import profile_session
from reign.domain.enums import Currency
from reign.domain.holding_income import HoldingIncome, HoldingIncomeInput, income_totals_by_currency
from reign.domain.models import Account, Holding, HoldingIncomeRecord
from reign.services.holding_income import income_receipt

router = APIRouter()


class IncomeHistory(BaseModel):
    receipts: list[HoldingIncome]
    totals_by_currency: dict[Currency, str]


@router.post("/{holding_id}/income", response_model=HoldingIncome, status_code=201)
async def add_income_receipt(
    holding_id: int, payload: HoldingIncomeInput, session: AsyncSession = Depends(profile_session)
):
    await session.execute(text("BEGIN IMMEDIATE"))
    holding = await session.get(Holding, holding_id)
    if holding is None:
        raise HTTPException(status_code=404, detail="Holding not found")
    if await session.get(Account, holding.account_id) is None:
        raise HTTPException(status_code=409, detail="Holding must belong to an existing account")
    entry = HoldingIncomeRecord(
        holding_id=holding.id,
        paid_on=payload.paid_on,
        amount=format(payload.amount, "f"),
        currency=payload.currency,
    )
    session.add(entry)
    await session.flush()
    result = income_receipt(entry)
    await session.commit()
    return result


@router.get("/{holding_id}/income", response_model=IncomeHistory)
async def get_income_history(holding_id: int, session: AsyncSession = Depends(profile_session)):
    if await session.get(Holding, holding_id) is None:
        raise HTTPException(status_code=404, detail="Holding not found")
    rows = await session.scalars(
        select(HoldingIncomeRecord)
        .where(HoldingIncomeRecord.holding_id == holding_id)
        .order_by(HoldingIncomeRecord.paid_on, HoldingIncomeRecord.id)
    )
    receipts = [income_receipt(row) for row in rows]
    return IncomeHistory(
        receipts=receipts,
        totals_by_currency={
            currency: format(total, "f")
            for currency, total in income_totals_by_currency(receipts).items()
        },
    )

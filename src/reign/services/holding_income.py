"""Read and map append-only holding income records."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reign.domain.holding_income import HoldingIncome
from reign.domain.models import Holding, HoldingIncomeRecord


def income_receipt(record: HoldingIncomeRecord) -> HoldingIncome:
    return HoldingIncome(
        id=record.id,
        holding_id=record.holding_id,
        paid_on=record.paid_on,
        amount=record.amount,
        currency=record.currency,
    )


async def has_income(
    session: AsyncSession, *, holding_id: int | None = None, account_id: int | None = None
) -> bool:
    statement = select(HoldingIncomeRecord.id)
    if account_id is not None:
        statement = statement.join(Holding).where(Holding.account_id == account_id)
    if holding_id is not None:
        statement = statement.where(HoldingIncomeRecord.holding_id == holding_id)
    return await session.scalar(statement.limit(1)) is not None

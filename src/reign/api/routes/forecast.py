"""Forecast API routes - projection from active recurring (future, calendar-correct)."""

from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from reign.adapters.repository import AccountRepository, RecurringRepository, TransactionRepository
from reign.api.routes.profiles import profile_session
from reign.api.schemas import (
    AccountForecastDay,
    AccountForecastResponse,
    ForecastResponse,
    RecurringOut,
)
from reign.domain.period import Period
from reign.exceptions import NotFoundError

router = APIRouter()
ACCOUNT_FORECAST_DAYS = 30
MAX_FORECAST_SNAPSHOT = date.max - timedelta(days=ACCOUNT_FORECAST_DAYS)


@router.get("", response_model=ForecastResponse)
async def get_forecast(currency: str = "IDR", session: AsyncSession = Depends(profile_session)):
    rec_repo = RecurringRepository(session)
    now = datetime.now()
    current = Period.from_raw(now.year, now.month, currency)
    recurring = await rec_repo.list_active()
    active = [r for r in recurring if (r.currency or "IDR") == current.as_currency_str()]
    months = []
    for i in range(3):
        p = current.add_months(i)
        income = sum((r.amount for r in active if r.amount > 0), Decimal("0"))
        expense = sum((r.amount for r in active if r.amount < 0), Decimal("0"))
        months.append(
            {
                "label": p.label(),
                "income": income,
                "expense": expense,
                "net": income + expense,
            }
        )
    return ForecastResponse(
        months=months,
        recurring=[RecurringOut.model_validate(r) for r in recurring],
    )


@router.get("/accounts/{account_id}", response_model=AccountForecastResponse)
async def get_account_forecast(
    account_id: int,
    as_of: date | None = Query(default=None, le=MAX_FORECAST_SNAPSHOT),
    session: AsyncSession = Depends(profile_session),
):
    """Preview one account for 30 days using recurring templates only.

    Future-dated ledger entries, currency conversion, and unscheduled spending
    are excluded. This endpoint does not post transactions.
    """
    snapshot = as_of or date.today()
    try:
        account = await AccountRepository(session).get(account_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e

    ledger = await TransactionRepository(session).get_account_ledger_total(
        account.id, account.currency, snapshot
    )
    opening = account.initial_balance + ledger
    recurring = await RecurringRepository(session).list_active_for_account(
        account.id, account.currency
    )
    scheduled: dict[int, Decimal] = defaultdict(Decimal)
    for template in recurring:
        scheduled[template.day_of_month] += template.amount

    closing = opening
    zero = Decimal("0")
    days = []
    for offset in range(1, ACCOUNT_FORECAST_DAYS + 1):
        day = snapshot + timedelta(days=offset)
        last_day = monthrange(day.year, day.month)[1]
        due_days = range(day.day, 32) if day.day == last_day else (day.day,)
        change = sum((scheduled.get(d, zero) for d in due_days), zero)
        closing += change
        days.append(AccountForecastDay(date=day, change=change, closing_balance=closing))
    return AccountForecastResponse(
        account_id=account.id,
        currency=account.currency,
        as_of=snapshot,
        opening_balance=opening,
        days=days,
    )

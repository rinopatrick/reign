"""Account API routes."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from reign.adapters.repository import AccountRepository
from reign.api.routes.profiles import profile_session
from reign.api.schemas import AccountCreate, AccountOut
from reign.domain.models import Account
from reign.services.holding_income import has_income

router = APIRouter()


@router.get("", response_model=list[AccountOut])
async def list_accounts(session: AsyncSession = Depends(profile_session)):
    repo = AccountRepository(session)
    return await repo.list()


@router.post("", response_model=AccountOut, status_code=201)
async def create_account(data: AccountCreate, session: AsyncSession = Depends(profile_session)):
    repo = AccountRepository(session)
    account = Account(**data.model_dump())
    return await repo.create(account)


@router.delete("/{account_id}")
async def delete_account(account_id: int, session: AsyncSession = Depends(profile_session)):
    await session.execute(text("BEGIN IMMEDIATE"))
    repo = AccountRepository(session)
    await repo.get(account_id)
    if await has_income(session, account_id=account_id):
        raise HTTPException(
            status_code=409, detail="This account has dividend receipts and cannot be deleted"
        )
    await repo.delete(account_id)
    return {"message": "Account deleted"}

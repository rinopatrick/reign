"""Seed default categories and sample data."""

from collections.abc import Awaitable, Callable
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from reign.domain.models import Account, AppSetting, Category, HoldingIncomeRecord

DEFAULT_CATEGORIES = [
    # Income
    {"name": "Salary", "type": "income", "color": "#06D6A0", "keywords": "salary,gaji,thr,bonus"},
    {
        "name": "Investment",
        "type": "income",
        "color": "#118AB2",
        "keywords": "dividend,interest,deposito,bunga",
    },
    {
        "name": "Freelance",
        "type": "income",
        "color": "#073B4C",
        "keywords": "freelance,project,consulting",
    },
    # Expense
    {
        "name": "Food",
        "type": "expense",
        "color": "#EF476F",
        "keywords": "restaurant,starbucks,cafe,food,makan,kfc,mcd,gofood,grabfood,shopeefood",
    },
    {
        "name": "Transport",
        "type": "expense",
        "color": "#FFD166",
        "keywords": "gojek,grab,taxi,uber,bus,train,mrt,pertamina,shell,bp,transport",
    },
    {
        "name": "Utilities",
        "type": "expense",
        "color": "#06D6A0",
        "keywords": "pln,pdam,internet,wifi,phone,pulsa,listrik,air,gas",
    },
    {
        "name": "Healthcare",
        "type": "expense",
        "color": "#118AB2",
        "keywords": "pharmacy,doctor,hospital,clinic,apotek,dokter,rs",
    },
    {
        "name": "Entertainment",
        "type": "expense",
        "color": "#073B4C",
        "keywords": "netflix,spotify,youtube,cinema,bioskop,game,steam",
    },
    {
        "name": "Shopping",
        "type": "expense",
        "color": "#EF476F",
        "keywords": "tokopedia,shopee,lazada,amazon,mall,store,belanja",
    },
    {
        "name": "Transfer",
        "type": "transfer",
        "color": "#718096",
        "keywords": "transfer,tf,trf,kliring,rtgs",
    },
    {
        "name": "Admin Fee",
        "type": "expense",
        "color": "#94A3B8",
        "keywords": "biaya admin,admin fee,monthly fee,maintenance fee,bank fee",
    },
]


SCHEMA_VERSION = 10

# Ordered forward migrations: version -> async callable taking AsyncSession.
# Runner executes every registered migrator from stored+1 to SCHEMA_VERSION
# inside one transaction, then stamps the new version. Additive-only per ADR-001.
MIGRATIONS: dict[int, Callable[[AsyncSession], Awaitable[None]]] = {}


async def _migrate_to_v9_add_transaction_external_id(session: AsyncSession) -> None:
    """Add nullable transactions.external_id for future bank-sync dedupe."""
    cols = [
        row[1] for row in (await session.execute(text("PRAGMA table_info(transactions)"))).all()
    ]
    if "external_id" not in cols:
        await session.execute(text("ALTER TABLE transactions ADD COLUMN external_id VARCHAR(100)"))


MIGRATIONS[9] = _migrate_to_v9_add_transaction_external_id


async def _migrate_to_v10_create_holding_income(session: AsyncSession) -> None:
    """Add a table without modifying holdings, prices, or existing transactions."""
    connection = await session.connection()
    await connection.run_sync(
        lambda sync_connection: HoldingIncomeRecord.__table__.create(
            sync_connection, checkfirst=True
        )
    )


MIGRATIONS[10] = _migrate_to_v10_create_holding_income


async def seed_categories(session: AsyncSession) -> None:
    """Insert default categories if none exist."""
    result = await session.execute(select(Category))
    if result.scalars().first():
        return
    for data in DEFAULT_CATEGORIES:
        session.add(Category(**data))
    await session.commit()


async def seed_demo_account(session: AsyncSession) -> None:
    """Insert a demo cash account if none exist."""
    result = await session.execute(select(Account))
    if result.scalars().first():
        return
    session.add(Account(name="Cash", type="cash", currency="IDR", initial_balance=Decimal("0")))
    await session.commit()


async def ensure_schema_version(session: AsyncSession) -> int:
    """Stamp fresh DBs with SCHEMA_VERSION; reject DBs newer than the app.

    Returns the stored version. Raises RuntimeError when the database was
    written by a newer app version (open would risk silent corruption).
    Downgrade path: backup -> fresh DB -> restore.
    """
    result = await session.execute(select(AppSetting).where(AppSetting.key == "schema_version"))
    row = result.scalar_one_or_none()
    if row is None:
        row = AppSetting(key="schema_version", value=str(SCHEMA_VERSION))
        session.add(row)
        await session.commit()
        return SCHEMA_VERSION
    try:
        stored = int(row.value or 0)
    except (TypeError, ValueError):
        stored = 0
    if stored > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema v{stored} is newer than app schema v{SCHEMA_VERSION}. "
            "Update the app, or restore from backup."
        )
    for version in range(stored + 1, SCHEMA_VERSION + 1):
        migrator = MIGRATIONS.get(version)
        if migrator is not None:
            await migrator(session)
    row.value = str(SCHEMA_VERSION)
    session.add(row)
    await session.commit()
    return SCHEMA_VERSION

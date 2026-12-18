"""FastAPI application factory."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from reign.adapters.database import AsyncSessionLocal, init_db
from reign.api.errors import register_handlers
from reign.api.routes.accounts import router as accounts_router
from reign.api.routes.backup import backup_scheduler, market_scheduler, router as backup_router
from reign.api.routes.budgets import router as budgets_router
from reign.api.routes.categories import router as categories_router
from reign.api.routes.dashboard import router as dashboard_router
from reign.api.routes.forecast import router as forecast_router
from reign.api.routes.goals import router as goals_router
from reign.api.routes.holding_income import router as holding_income_router
from reign.api.routes.holdings import router as holdings_router
from reign.api.routes.profiles import router as profiles_router
from reign.api.routes.recurring import router as recurring_router
from reign.api.routes.reports import router as reports_router
from reign.api.routes.settings import router as settings_router
from reign.api.routes.transactions import router as transactions_router
from reign.config import settings
from reign.logging import setup_logging
from reign.utils.seed import ensure_schema_version, seed_categories, seed_demo_account


@asynccontextmanager
async def lifespan(_app: FastAPI):
    setup_logging()
    await init_db()
    async with AsyncSessionLocal() as session:
        await ensure_schema_version(session)
        await seed_categories(session)
        await seed_demo_account(session)
    # Keep a reference so the scheduler is not GC'd (RUF006).
    _app.state.backup_task = asyncio.create_task(backup_scheduler())
    _app.state.market_task = asyncio.create_task(market_scheduler())
    yield


app = FastAPI(
    title="Reign",
    version="0.7.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Accept"],
)

register_handlers(app)

app.include_router(accounts_router, prefix="/api/accounts", tags=["accounts"])
app.include_router(categories_router, prefix="/api/categories", tags=["categories"])
app.include_router(transactions_router, prefix="/api/transactions", tags=["transactions"])
app.include_router(budgets_router, prefix="/api/budgets", tags=["budgets"])
app.include_router(dashboard_router, prefix="/api/dashboard", tags=["dashboard"])
app.include_router(goals_router, prefix="/api/goals", tags=["goals"])
app.include_router(holdings_router, prefix="/api/holdings", tags=["holdings"])
app.include_router(holding_income_router, prefix="/api/holdings", tags=["holdings"])
app.include_router(profiles_router, prefix="/api/profiles", tags=["profiles"])
app.include_router(forecast_router, prefix="/api/forecast", tags=["forecast"])
app.include_router(backup_router, prefix="/api", tags=["backup"])
app.include_router(reports_router, prefix="/api/reports", tags=["reports"])
app.include_router(recurring_router, prefix="/api/recurring", tags=["recurring"])
app.include_router(settings_router, prefix="/api/settings", tags=["settings"])

app.mount("/static", StaticFiles(directory="src/reign/static"), name="static")


@app.get("/health")
async def health_check():
    return {"status": "healthy"}


@app.get("/")
async def root():
    return FileResponse("src/reign/static/index.html")

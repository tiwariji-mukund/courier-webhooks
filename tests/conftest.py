"""Tests run against a real Postgres: the guarantees live in its constraints.

Point COURIER_DATABASE_URL at a throwaway database before running pytest.
The suite migrates it to head and empties the tables between tests.
"""

import asyncio
import os

os.environ.setdefault(
    "COURIER_DATABASE_URL", "postgresql+psycopg://courier:courier@localhost:5432/courier_test"
)

from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from courier.db import SessionLocal, engine
from courier.main import app

ROOT = Path(__file__).resolve().parents[1]


def pytest_asyncio_loop_factories(config, item):
    # psycopg async can't use Windows' default ProactorEventLoop; selector is already the default elsewhere.
    return {"selector": asyncio.SelectorEventLoop}


@pytest.fixture(scope="session", autouse=True)
def migrated_db() -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")


@pytest.fixture(autouse=True)
async def clean_tables():
    async with engine.begin() as conn:
        await conn.execute(
            text("TRUNCATE delivery_attempts, deliveries, events, subscriptions RESTART IDENTITY")
        )
    yield


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def session_factory():
    return SessionLocal

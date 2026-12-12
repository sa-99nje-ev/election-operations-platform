import asyncio
import os
import sys

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from tests.isolation_guard import require_isolated_database

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def pytest_sessionstart(session):
    if session.config.option.collectonly:
        return
    try:
        require_isolated_database(os.environ)
    except ValueError as exc:
        raise pytest.UsageError(
            f"Refusing unsafe test execution: {exc}. "
            "Run uv run --no-sync python scripts/verification/isolated_test_stack.py"
        ) from None


@pytest_asyncio.fixture
async def client():
    from app.main import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


@pytest_asyncio.fixture
async def db_session():
    # The session-start guard verifies DATABASE_URL before this fixture can run.
    from app.database import AsyncSessionLocal
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise

@pytest.fixture(autouse=True)
def independent_rate_limit_namespace(monkeypatch):
    from uuid import uuid4
    from app.core import rate_limit
    monkeypatch.setattr(rate_limit,'_test_namespace',uuid4().hex)

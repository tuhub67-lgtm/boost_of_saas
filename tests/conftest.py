"""Pytest fixtures shared across all test modules."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base, get_session
from app.main import create_app
from app.models.business import Business
from app.models.subscription import Subscription
from app.models.user import User

# In-memory SQLite for unit tests (faster; integration tests use real PG)
TEST_DB_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest_asyncio.fixture(scope="function")
async def db_engine() -> AsyncGenerator[Any, None]:
    """Create in-memory SQLite engine per test function."""
    engine = create_async_engine(TEST_DB_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def db_session(db_engine: Any) -> AsyncGenerator[AsyncSession, None]:
    """Provide a transactional DB session per test, rolled back after."""
    SessionFactory = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    async with SessionFactory() as session:
        yield session


@pytest_asyncio.fixture(scope="function")
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    """HTTP test client with overridden DB session."""
    app = create_app()
    app.dependency_overrides[get_session] = lambda: db_session

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as ac:
        yield ac


@pytest.fixture
def mock_redis() -> MagicMock:
    """Mock Redis client for unit tests."""
    redis = MagicMock()
    redis.get = AsyncMock(return_value=None)
    redis.set = AsyncMock(return_value=True)
    redis.incr = AsyncMock(return_value=1)
    redis.expire = AsyncMock(return_value=True)
    redis.delete = AsyncMock(return_value=1)
    redis.eval = AsyncMock(return_value=1)
    redis.pipeline = MagicMock(return_value=redis)
    redis.execute = AsyncMock(return_value=[0, 1, 1, True])
    redis.zremrangebyscore = AsyncMock(return_value=0)
    redis.zadd = AsyncMock(return_value=1)
    redis.zcard = AsyncMock(return_value=1)
    return redis


@pytest.fixture
def sample_user() -> User:
    """Pre-built User fixture with no PII (152-ФЗ safe for test data)."""
    return User(
        id=uuid.uuid4(),
        email="test-[EMAIL]@example.com",
        phone=None,
        status="active",
        is_verified=True,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )


@pytest.fixture
def sample_business(sample_user: User) -> Business:
    return Business(
        id=uuid.uuid4(),
        user_id=sample_user.id,
        name="Test Shop",
        niche="bakery",
        channel_links={"telegram": "@testshop"},
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )


@pytest.fixture
def active_subscription(sample_business: Business) -> Subscription:
    now = datetime.now(timezone.utc)
    return Subscription(
        id=uuid.uuid4(),
        business_id=sample_business.id,
        plan="start",
        status="active",
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
    )


@pytest.fixture
def free_subscription(sample_business: Business) -> Subscription:
    now = datetime.now(timezone.utc)
    return Subscription(
        id=uuid.uuid4(),
        business_id=sample_business.id,
        plan="free",
        status="active",
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
    )


@pytest.fixture
def podyom_subscription(sample_business: Business) -> Subscription:
    now = datetime.now(timezone.utc)
    return Subscription(
        id=uuid.uuid4(),
        business_id=sample_business.id,
        plan="podyom",
        status="active",
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
    )

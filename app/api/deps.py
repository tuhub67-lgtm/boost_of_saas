"""FastAPI dependency injection: DB session, Redis, current user, rate limiter."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Annotated

import structlog
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_session
from app.limits.rate_limiter import SlidingWindowRateLimiter
from app.models.business import Business
from app.models.subscription import Subscription
from app.models.user import User

settings = get_settings()
logger = structlog.get_logger(__name__)
security = HTTPBearer()

_redis_pool: Redis | None = None  # type: ignore[type-arg]


async def get_redis() -> AsyncGenerator[Redis, None]:  # type: ignore[type-arg]
    """Yield a Redis connection from the shared pool."""
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = Redis.from_url(str(settings.redis_url), decode_responses=True)
    yield _redis_pool


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(security)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Validate JWT bearer token and return authenticated User.

    Args:
        credentials: Bearer token from Authorization header.
        session: Async DB session.

    Returns:
        Authenticated User record.

    Raises:
        HTTPException 401: On invalid, expired, or missing token.
    """
    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.app_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
        user_id: str = payload.get("sub", "")
        if not user_id:
            raise JWTError("Missing sub claim")
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    result = await session.execute(
        select(User).where(User.id == user_id, User.status == "active")
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or suspended",
        )
    return user


async def get_current_business(
    business_id: str,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Business:
    """Load and authorize business resource for the current user.

    Args:
        business_id: UUID of the requested business (path parameter).
        current_user: Authenticated user from JWT.
        session: Async DB session.

    Returns:
        Business record owned by current user.

    Raises:
        HTTPException 404: If business not found or not owned by current user.
    """
    import uuid  # noqa: PLC0415

    result = await session.execute(
        select(Business).where(
            Business.id == uuid.UUID(business_id),
            Business.user_id == current_user.id,
        )
    )
    business = result.scalar_one_or_none()
    if not business:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")
    return business


async def get_active_subscription(
    business: Annotated[Business, Depends(get_current_business)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Subscription:
    """Load the active subscription for a business.

    Args:
        business: Authorized business record.
        session: Async DB session.

    Returns:
        Active or trial Subscription record.

    Raises:
        HTTPException 402: If no active subscription exists.
    """
    result = await session.execute(
        select(Subscription).where(
            Subscription.business_id == business.id,
            Subscription.status.in_(["active", "trial"]),
        )
    )
    subscription = result.scalar_one_or_none()
    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="No active subscription. Please subscribe to continue.",
        )
    return subscription


async def check_api_rate_limit(
    request: Request,
    redis: Annotated[Redis, Depends(get_redis)],  # type: ignore[type-arg]
) -> None:
    """Global sliding-window rate limit: 60 req/min per IP.

    Args:
        request: Incoming HTTP request (for client IP extraction).
        redis: Redis connection for counter storage.

    Raises:
        HTTPException 429: On rate limit exceeded.
    """
    client_ip = request.client.host if request.client else "unknown"
    limiter = SlidingWindowRateLimiter(redis=redis)
    allowed, count = await limiter.is_allowed(identifier=client_ip)
    if not allowed:
        logger.warning("rate_limit_exceeded", client_ip=client_ip, count=count)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded: {count} requests/min. Limit is 60.",
            headers={"Retry-After": "60"},
        )

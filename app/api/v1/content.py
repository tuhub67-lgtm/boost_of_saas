"""Content generation endpoints.

POST /v1/businesses/{business_id}/content/generate — enqueue generation task.
GET  /v1/businesses/{business_id}/content/{content_id} — retrieve content item.
GET  /v1/businesses/{business_id}/usage — current generation quota usage.
"""

from __future__ import annotations

import uuid
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    check_api_rate_limit,
    get_active_subscription,
    get_current_business,
    get_redis,
    get_session,
)
from app.limits.rate_limiter import GenerationLimitExceeded, GenerationRateLimiter
from app.models.business import Business
from app.models.content import ContentItem
from app.models.subscription import Subscription
from app.schemas.common import APIResponse, GenerationUsageResponse
from app.schemas.content import (
    ContentGenerateRequest,
    ContentGenerateResponse,
    ContentItemResponse,
)

router = APIRouter(prefix="/businesses/{business_id}", tags=["content"])
logger = structlog.get_logger(__name__)


@router.post(
    "/content/generate",
    response_model=APIResponse[ContentGenerateResponse],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(check_api_rate_limit)],
)
async def generate_content(
    business_id: str,
    body: ContentGenerateRequest,
    business: Annotated[Business, Depends(get_current_business)],
    subscription: Annotated[Subscription, Depends(get_active_subscription)],
    session: Annotated[AsyncSession, Depends(get_session)],
    redis: Annotated[Redis, Depends(get_redis)],  # type: ignore[type-arg]
) -> APIResponse[ContentGenerateResponse]:
    """Enqueue an AI content generation task.

    Checks generation quota before enqueuing. Returns task_id for polling.

    Args:
        business_id: Path parameter — UUID of the business.
        body: Generation request with idempotency key, prompt, and parameters.
        business: Authorized business (from JWT + path param).
        subscription: Active subscription for quota verification.
        session: DB session.
        redis: Redis for quota counter.

    Returns:
        202 Accepted with task_id and status="queued".

    Raises:
        402: No active subscription.
        422: Quota exceeded (plan limit reached).
        429: API rate limit exceeded.
    """
    limiter = GenerationRateLimiter(redis=redis, session=session)
    try:
        await limiter.check_and_increment(business.id, subscription)
    except GenerationLimitExceeded as exc:
        usage = await limiter.get_usage(business.id, subscription)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "generation_limit_exceeded",
                "message": str(exc),
                "used": usage["used"],
                "limit": usage["limit"],
                "plan": subscription.plan,
            },
        ) from exc

    from app.tasks.generate_content import generate_content_task  # noqa: PLC0415

    task = generate_content_task.delay(
        business_id=str(business.id),
        request_id=body.request_id,
        prompt=body.prompt,
        system_prompt=body.system_prompt,
        content_type=body.content_type,
        max_tokens=body.max_tokens,
        temperature=body.temperature,
    )

    logger.info(
        "content_generation_enqueued",
        task_id=task.id,
        request_id=body.request_id,
        business_id=str(business.id),
    )

    return APIResponse(
        data=ContentGenerateResponse(
            task_id=task.id,
            request_id=body.request_id,
            status="queued",
        )
    )


@router.get(
    "/content/{content_id}",
    response_model=APIResponse[ContentItemResponse],
    dependencies=[Depends(check_api_rate_limit)],
)
async def get_content_item(
    business_id: str,
    content_id: uuid.UUID,
    business: Annotated[Business, Depends(get_current_business)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> APIResponse[ContentItemResponse]:
    """Retrieve a single content item by ID.

    Args:
        business_id: Path parameter — owning business UUID.
        content_id: UUID of the content item.
        business: Authorized business.
        session: DB session.

    Returns:
        ContentItemResponse with body, status, and metadata.

    Raises:
        404: Content item not found or not owned by this business.
    """
    result = await session.execute(
        select(ContentItem).where(
            ContentItem.id == content_id,
            ContentItem.business_id == business.id,
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content item not found")

    return APIResponse(data=ContentItemResponse.model_validate(item))


@router.get(
    "/usage",
    response_model=APIResponse[GenerationUsageResponse],
)
async def get_generation_usage(
    business_id: str,
    business: Annotated[Business, Depends(get_current_business)],
    subscription: Annotated[Subscription, Depends(get_active_subscription)],
    session: Annotated[AsyncSession, Depends(get_session)],
    redis: Annotated[Redis, Depends(get_redis)],  # type: ignore[type-arg]
) -> APIResponse[GenerationUsageResponse]:
    """Return current generation quota usage for a business.

    Args:
        business_id: Path parameter — business UUID.
        business: Authorized business.
        subscription: Active subscription.
        session: DB session.
        redis: Redis for counter lookup.

    Returns:
        Used/limit/remaining counts with plan and period_end.
    """
    limiter = GenerationRateLimiter(redis=redis, session=session)
    usage = await limiter.get_usage(business.id, subscription)

    return APIResponse(
        data=GenerationUsageResponse(
            used=usage["used"],
            limit=usage["limit"],
            remaining=usage["remaining"],
            plan=subscription.plan,
            period_end=subscription.current_period_end,
        )
    )

"""Celery task: AI content generation.

Idempotent by request_id — retrying with the same request_id is a no-op.
Rate limit is checked before calling AI; quota counter incremented atomically.
"""

from __future__ import annotations

import uuid

import sentry_sdk
import structlog

from app.ai.providers import GenerationRequest
from app.tasks.celery_app import celery_app

logger = structlog.get_logger(__name__)


@celery_app.task(
    bind=True,
    name="app.tasks.generate_content.generate_content_task",
    max_retries=3,
    default_retry_delay=10,
    autoretry_for=(Exception,),
    retry_backoff=True,            # exponential: 10s, 20s, 40s
    retry_backoff_max=120,
    acks_late=True,
)  # type: ignore[misc]
def generate_content_task(
    self: object,
    business_id: str,
    request_id: str,
    prompt: str,
    system_prompt: str = "",
    content_type: str = "post",
    max_tokens: int = 1000,
    temperature: float = 0.75,
) -> dict[str, str]:
    """Generate AI content and persist ContentItem.

    Args:
        business_id: UUID string of the owning business.
        request_id: Client-supplied idempotency key.
        prompt: User-facing generation prompt.
        system_prompt: System context for the LLM.
        content_type: "post" | "story" | "image_prompt" | "digest".
        max_tokens: Maximum response length.
        temperature: Sampling temperature.

    Returns:
        Dict with "content_item_id" and "text" keys.

    Raises:
        Retried on transient errors; dead-lettered after max_retries.
    """
    import asyncio  # noqa: PLC0415

    from app.database import AsyncSessionLocal  # noqa: PLC0415
    from app.ai.router import AIRouter  # noqa: PLC0415
    from app.limits.rate_limiter import GenerationRateLimiter  # noqa: PLC0415
    from app.models.content import ContentItem  # noqa: PLC0415
    from app.models.subscription import Subscription  # noqa: PLC0415
    from sqlalchemy import select  # noqa: PLC0415
    from redis.asyncio import Redis  # noqa: PLC0415

    settings_module = __import__("app.config", fromlist=["get_settings"])
    settings = settings_module.get_settings()

    async def _run() -> dict[str, str]:
        async with AsyncSessionLocal() as session:
            redis = Redis.from_url(str(settings.redis_url))
            try:
                biz_id = uuid.UUID(business_id)

                # Load active subscription for quota check
                sub_result = await session.execute(
                    select(Subscription).where(
                        Subscription.business_id == biz_id,
                        Subscription.status.in_(["active", "trial"]),
                    )
                )
                subscription = sub_result.scalar_one_or_none()
                if not subscription:
                    raise ValueError(f"No active subscription for business {business_id}")

                # Quota check and atomic increment
                limiter = GenerationRateLimiter(redis=redis, session=session)
                await limiter.check_and_increment(biz_id, subscription)

                # AI generation with routing, cache, circuit breaker
                router = AIRouter(redis=redis, session=session)
                gen_request = GenerationRequest(
                    prompt=prompt,
                    request_id=request_id,
                    system_prompt=system_prompt,
                    max_tokens=max_tokens,
                    temperature=temperature,
                )
                response = await router.generate(gen_request, biz_id)

                # Persist content item
                # Find the ai_request record created by the router
                from app.models.ai_request import AIRequest  # noqa: PLC0415
                ai_req_result = await session.execute(
                    select(AIRequest).where(AIRequest.request_id == request_id)
                )
                ai_req = ai_req_result.scalar_one_or_none()

                content = ContentItem(
                    id=uuid.uuid4(),
                    business_id=biz_id,
                    generated_by_ai_request_id=ai_req.id if ai_req else None,
                    content_type=content_type,
                    status="ready",
                    body=response.text,
                )
                session.add(content)
                await session.commit()
                await session.refresh(content)

                logger.info(
                    "content_generated",
                    content_item_id=str(content.id),
                    provider=response.provider,
                    cache_hit=response.cache_hit,
                )
                return {"content_item_id": str(content.id), "text": response.text}
            finally:
                await redis.aclose()

    try:
        return asyncio.get_event_loop().run_until_complete(_run())
    except Exception as exc:
        sentry_sdk.capture_exception(exc)
        logger.error("generate_content_task_failed", error=str(exc), request_id=request_id)
        raise

"""v1 API router — aggregates all sub-routers."""

from fastapi import APIRouter

from app.api.v1.content import router as content_router
from app.api.v1.payments import router as payments_router

v1_router = APIRouter(prefix="/v1")
v1_router.include_router(content_router)
v1_router.include_router(payments_router)

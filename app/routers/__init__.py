from fastapi import APIRouter

from app.routers.config import router as config_router
from app.routers.health import router as health_router
from app.routers.logs_users import router as logs_users_router
from app.routers.profiles import router as profiles_router
from app.routers.scheduler import router as scheduler_router
from app.routers.transfer import router as transfer_router
from app.routers.voice_chat import router as voice_chat_router

ALL_ROUTERS: tuple[APIRouter, ...] = (
    health_router,
    config_router,
    profiles_router,
    voice_chat_router,
    logs_users_router,
    scheduler_router,
    transfer_router,
)

"""Auth API: login, register, logout, me, password reset (aggregated router)."""

from __future__ import annotations

from fastapi import APIRouter

from app.presentation.api.v1.auth import devices, password_reset, session

router = APIRouter()
router.include_router(session.router)
router.include_router(password_reset.router)

admin_router = APIRouter()
admin_router.include_router(session.admin_router)
admin_router.include_router(devices.router)

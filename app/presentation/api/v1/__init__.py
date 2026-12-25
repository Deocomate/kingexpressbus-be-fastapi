"""API v1 root router."""

from fastapi import APIRouter

from app.presentation.api.v1 import auth, bookings, hotels, public, tours, whatsapp
from app.presentation.api.v1.admin import admin_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(auth.admin_router)
api_router.include_router(bookings.router)
api_router.include_router(hotels.router)
api_router.include_router(tours.router)
api_router.include_router(public.router)
api_router.include_router(whatsapp.router)
api_router.include_router(admin_router)

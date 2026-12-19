"""Regression tests for the full-project review fixes (security + contact)."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

from app.application.auth import customer_accounts
from app.core.config import Settings
from app.core.rate_limit import rate_limiter
from app.core.security import check_login_password, hash_password, verify_password
from app.infrastructure.mail.mail_sender import RecordingMailSender, set_mail_sender
from app.infrastructure.persistence.models import User
from app.infrastructure.persistence.session import AsyncSessionLocal
from app.infrastructure.storage import uploads
from app.main import app

ORIGIN = "http://localhost:3000"


# --- uploads: path traversal + file type ---


@pytest.mark.parametrize(
    "target",
    ["../../app", "..", "a/../../x", "Uploads", "admin-tmp/u1", "c:/windows", ""],
)
def test_upload_target_dir_rejects_escape(tmp_path: Path, target: str) -> None:
    with pytest.raises(HTTPException) as exc:
        uploads._safe_target_dir(tmp_path, target)
    assert exc.value.status_code == 422


def test_upload_target_dir_accepts_known_folders(tmp_path: Path) -> None:
    for target in ("hotel-rooms", "web-profiles", "/tours/", "uploads/2026"):
        name, dest = uploads._safe_target_dir(tmp_path, target)
        assert dest.is_relative_to(tmp_path.resolve())
        assert not name.startswith("/")


class _FakeUpload:
    def __init__(self, filename: str, data: bytes = b"x") -> None:
        self.filename = filename
        self._data = data

    async def read(self, size: int = -1) -> bytes:
        return self._data if size < 0 else self._data[:size]


@pytest.mark.parametrize("filename", ["evil.svg", "page.html", "shell.php", "noext"])
async def test_stage_file_rejects_non_images(tmp_path: Path, filename: str) -> None:
    settings = Settings(upload_root=str(tmp_path))
    with pytest.raises(HTTPException) as exc:
        await uploads.stage_file(settings, user_id=1, file=_FakeUpload(filename))
    assert exc.value.status_code == 422


async def test_stage_file_accepts_image(tmp_path: Path) -> None:
    settings = Settings(upload_root=str(tmp_path))
    token = await uploads.stage_file(settings, user_id=1, file=_FakeUpload("Photo.JPG"))
    assert token


# --- login timing / password-less accounts ---


def test_check_login_password_handles_missing_hash() -> None:
    assert check_login_password("whatever", None) is False
    hashed = hash_password("Password1!")
    assert check_login_password("Password1!", hashed) is True
    assert check_login_password("wrong", hashed) is False


# --- default secrets guard ---


def test_settings_reject_default_secrets_in_production() -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, app_env="production", jwt_secret="x" * 40)
    ok = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="j" * 40,
        success_url_signing_key="s" * 40,
    )
    assert ok.app_env == "production"
    assert Settings(_env_file=None, app_env="local").app_env == "local"


# --- register must not overwrite a pending account's password ---


@pytest.fixture
async def public_client() -> httpx.AsyncClient:
    rate_limiter._hits.clear()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
        headers={"Origin": ORIGIN},
    ) as client:
        yield client


async def test_reregister_keeps_pending_account_password(
    public_client: httpx.AsyncClient,
) -> None:
    set_mail_sender(RecordingMailSender())
    email = f"pending-{uuid.uuid4().hex[:10]}@example.com"
    try:
        first = await public_client.post(
            "/api/v1/auth/register",
            json={"name": "Owner", "email": email, "password": "OwnerPass1!"},
        )
        assert first.status_code == 201, first.text
        second = await public_client.post(
            "/api/v1/auth/register",
            json={"name": "Attacker", "email": email, "password": "Attacker1!"},
        )
        assert second.status_code == 201, second.text
        async with AsyncSessionLocal() as db:
            user = await customer_accounts.get_user_by_email(db, email)
            assert user is not None
            assert verify_password("OwnerPass1!", user.password)
            assert not verify_password("Attacker1!", user.password)
            assert user.name == "Owner"
    finally:
        set_mail_sender(None)
        async with AsyncSessionLocal() as db:
            await db.execute(User.__table__.delete().where(User.email == email))
            await db.commit()


# --- admin manual booking uses the same contact rules ---


async def test_admin_create_booking_validates_contact(admin_client) -> None:
    base = {
        "trip_id": 999999,
        "booking_date": "2030-01-01",
        "quantity": 1,
        "customer_name": "Phone Customer",
        "dropoff_stop_id": 1,
        "pickup_stop_id": 1,
        "total_price": 0,
        "payment_method": "cash_on_pickup",
    }
    none = await admin_client.post("/api/v1/admin/bookings", json=base)
    assert none.status_code == 422, none.text
    assert none.json()["detail"]["error"] == "contact_required"

    online = await admin_client.post(
        "/api/v1/admin/bookings",
        json={**base, "payment_method": "online_banking", "customer_phone": "+84912345678"},
    )
    assert online.status_code == 422, online.text
    assert online.json()["detail"]["error"] == "email_required_for_online"

    bad_phone = await admin_client.post(
        "/api/v1/admin/bookings", json={**base, "customer_phone": "090"}
    )
    assert bad_phone.json()["detail"]["error"] == "phone_invalid"

    # Valid phone-only contact passes validation (then fails on the fake trip).
    ok_contact = await admin_client.post(
        "/api/v1/admin/bookings", json={**base, "customer_phone": "0912345678"}
    )
    assert ok_contact.status_code != 422 or not isinstance(
        ok_contact.json().get("detail"), dict
    ), ok_contact.text


# --- sepay_return must not hand out the signed PII link before payment ---


@pytest.mark.parametrize("payment_status, has_url", [("unpaid", False), ("paid", True)])
async def test_sepay_return_success_url_only_when_paid(
    monkeypatch, payment_status: str, has_url: bool
) -> None:
    from types import SimpleNamespace

    from app.presentation.api.v1.bookings import payment_routes

    booking = SimpleNamespace(id=42, booking_code="KEBTEST", payment_status=payment_status)

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    async def _get(_session, _code):
        return booking

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(payment_routes, "AsyncSessionLocal", _Session)
    monkeypatch.setattr(payment_routes.booking_query, "get_booking_by_code", _get)
    monkeypatch.setattr(payment_routes.asyncio, "sleep", _no_sleep)
    rate_limiter._hits.clear()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        r = await client.get("/api/v1/payments/sepay/return/KEBTEST")
    assert r.status_code == 200, r.text
    assert bool(r.json()["success_url"]) is has_url

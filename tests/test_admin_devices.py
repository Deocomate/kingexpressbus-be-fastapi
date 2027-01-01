"""Admin sign-ins on phones and browsers, and confirmation by two admins at once."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select, text, update

from app.application.auth import admin_devices
from app.application.booking import booking_cancel, booking_status
from app.application.booking.booking_shared import BookingError
from app.infrastructure.persistence.models import AdminDevice, Booking, User
from app.infrastructure.persistence.session import AsyncSessionLocal
from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, LOCATION, ORIGIN

BASE = "/api/v1/admin/auth/devices"
BOOKINGS = "/api/v1/admin/bookings"


@pytest_asyncio.fixture
async def phone() -> AsyncIterator[httpx.AsyncClient]:
    """The app: no cookie, no Origin header, and an origin allowlist in force."""
    from app.core.config import get_settings
    from app.core.rate_limit import rate_limiter
    from app.main import app

    rate_limiter._hits.clear()
    strict = get_settings().model_copy(update={"cors_origins": ORIGIN})
    app.dependency_overrides[get_settings] = lambda: strict
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c
    app.dependency_overrides.pop(get_settings)
    async with AsyncSessionLocal() as db:
        await db.execute(delete(AdminDevice))
        await db.commit()


async def _login(client: httpx.AsyncClient, name: str = "Pixel 9") -> dict[str, str]:
    r = await client.post(
        f"{BASE}/login",
        json={
            "email": ADMIN_EMAIL,
            "password": ADMIN_PASSWORD,
            "device_name": name,
            "location": LOCATION,
        },
    )
    assert r.status_code == 200, r.text
    assert "set-cookie" not in r.headers
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def test_token_opens_admin_api_and_only_its_hash_is_stored(phone) -> None:
    auth = await _login(phone)
    assert (await phone.get(BOOKINGS, headers=auth)).status_code == 200
    # A write without Origin reaches the route: 404, not 403.
    assert (await phone.post(f"{BOOKINGS}/999999/confirm", headers=auth)).status_code == 404
    async with AsyncSessionLocal() as db:
        stored = await db.scalar(select(AdminDevice.token_hash))
    assert stored not in auth["Authorization"]


async def test_wrong_password_and_non_admin_are_refused(phone) -> None:
    body = {"email": ADMIN_EMAIL, "password": "nope", "device_name": "x", "location": LOCATION}
    assert (await phone.post(f"{BASE}/login", json=body)).status_code == 401
    async with AsyncSessionLocal() as db:
        admin = await db.scalar(select(User).where(User.email == ADMIN_EMAIL))
        customer = User(
            name="C", email="device-customer@example.com", password=admin.password, role="customer"
        )
        db.add(customer)
        await db.commit()
    try:
        body |= {"email": customer.email, "password": ADMIN_PASSWORD}
        assert (await phone.post(f"{BASE}/login", json=body)).status_code == 403
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(User).where(User.id == customer.id))
            await db.commit()


async def test_bad_bearer_never_falls_back_to_the_cookie(phone, admin_client) -> None:
    r = await admin_client.get(BOOKINGS, headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


async def test_cookie_write_still_needs_origin(phone, admin_client) -> None:
    del admin_client.headers["Origin"]
    r = await admin_client.post(f"{BOOKINGS}/999999/confirm")
    assert r.status_code == 403


async def test_lost_phone_can_be_signed_out_from_another(phone) -> None:
    lost, mine = await _login(phone, "Lost"), await _login(phone, "Mine")
    devices = (await phone.get(BASE, headers=mine)).json()
    assert {d["name"]: d["is_current"] for d in devices} == {"Lost": False, "Mine": True}
    lost_id = next(d["id"] for d in devices if d["name"] == "Lost")
    assert (await phone.delete(f"{BASE}/{lost_id}", headers=mine)).status_code == 200
    assert (await phone.get(BOOKINGS, headers=lost)).status_code == 401
    assert (await phone.get(BOOKINGS, headers=mine)).status_code == 200

    assert (await phone.post(f"{BASE}/logout", headers=mine)).status_code == 200
    assert (await phone.get(BOOKINGS, headers=mine)).status_code == 401


async def test_idle_phone_has_to_sign_in_again(phone) -> None:
    auth = await _login(phone)
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(AdminDevice).values(
                last_used_at=admin_devices._now() - timedelta(days=admin_devices.IDLE_DAYS + 1)
            )
        )
        await db.commit()
    assert (await phone.get(BOOKINGS, headers=auth)).status_code == 401


@pytest_asyncio.fixture
async def browser(phone) -> AsyncIterator[httpx.AsyncClient]:
    """A browser with its own cookies, against the same app as `phone`."""
    async with httpx.AsyncClient(
        transport=phone._transport,
        base_url="http://testserver",
        headers={
            "Origin": ORIGIN,
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140.0 Safari/537.36",
        },
    ) as c:
        yield c


async def _web_login(client: httpx.AsyncClient, **extra) -> httpx.Response:
    body = {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD, "location": LOCATION}
    return await client.post("/api/v1/admin/auth/login", json=body | extra)


async def test_no_location_no_sign_in(phone, browser) -> None:
    r = await _web_login(browser, location=None)
    assert r.status_code == 400 and "vị trí" in r.json()["detail"]
    assert "set-cookie" not in r.headers
    body = {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD, "device_name": "old app"}
    assert (await phone.post(f"{BASE}/login", json=body)).status_code == 400


async def test_remembered_browser_stays_30_days(browser) -> None:
    r = await _web_login(browser)
    assert r.status_code == 200, r.text
    assert "Max-Age=2592000" in r.headers["set-cookie"]
    (device,) = (await browser.get(BASE)).json()
    assert device["name"] == "Chrome trên Windows" and device["kind"] == "web"
    assert device["is_current"] and device["accuracy_m"] == 35
    assert (device["latitude"], device["longitude"]) == (21.03, 105.85)

    async with AsyncSessionLocal() as db:
        await db.execute(update(AdminDevice).values(expires_at=admin_devices._now()))
        await db.commit()
    assert (await browser.get(BOOKINGS)).status_code == 401


async def test_not_remembered_ends_with_the_browser(browser) -> None:
    r = await _web_login(browser, remember=False)
    assert "max-age" not in r.headers["set-cookie"].lower()
    (device,) = (await browser.get(BASE)).json()
    assert device["expires_at"] is not None


async def test_browser_signed_out_from_another_device(phone, browser) -> None:
    await _web_login(browser)
    mine = await _login(phone)
    assert (await phone.post(f"{BASE}/revoke-others", headers=mine)).status_code == 200
    assert (await browser.get(BOOKINGS)).status_code == 401
    assert (await browser.get("/api/v1/auth/me")).json() is None
    assert (await phone.get(BOOKINGS, headers=mine)).status_code == 200


async def test_signing_in_again_or_out_leaves_no_old_session(browser) -> None:
    await _web_login(browser)
    old = dict(browser.cookies)
    await _web_login(browser)
    assert len((await browser.get(BASE)).json()) == 1
    current = dict(browser.cookies)
    assert current != old
    await browser.post("/api/v1/auth/logout")
    # The cookie value kept by someone else is dead too.
    cookie = "; ".join(f"{k}={v}" for k, v in current.items())
    assert (await browser.get(BOOKINGS, headers={"Cookie": cookie})).status_code == 401


async def test_location_follows_the_device(browser) -> None:
    await _web_login(browser)
    r = await browser.post(f"{BASE}/location", json={"latitude": 22.33, "longitude": 103.84})
    assert r.status_code == 200
    (device,) = (await browser.get(BASE)).json()
    assert device["latitude"] == 22.33 and device["accuracy_m"] is None


async def test_customer_login_and_jwt_do_not_open_the_admin(browser) -> None:
    from app.core.config import get_settings
    from app.core.security import create_access_token

    async with AsyncSessionLocal() as db:
        admin = await db.scalar(select(User).where(User.email == ADMIN_EMAIL))
        admin.email_verified_at = admin_devices._now()
        await db.commit()
    body = {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
    r = await browser.post("/api/v1/auth/login", json=body)
    assert r.status_code == 403 and "set-cookie" not in r.headers
    browser.cookies.set(get_settings().cookie_name, create_access_token(admin.id, "admin"))
    assert (await browser.get(BOOKINGS)).status_code == 401


@pytest_asyncio.fixture
async def pending_id() -> AsyncIterator[int]:
    async with AsyncSessionLocal() as db:
        await db.execute(text("SET FOREIGN_KEY_CHECKS=0"))  # no trip or stops needed
        booking = Booking(
            booking_code="DEVICETEST1",
            trip_id=999999,
            dropoff_stop_id=999999,
            booking_date=date.today() + timedelta(days=3),
            customer_name="Khách",
            total_price=100_000,
            status="pending",
        )
        db.add(booking)
        await db.commit()
        await db.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    yield booking.id
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Booking).where(Booking.id == booking.id))
        await db.commit()


async def test_second_admin_confirming_gets_a_conflict(pending_id) -> None:
    async with AsyncSessionLocal() as slow, AsyncSessionLocal() as fast:
        # The slow request has already read the booking as pending.
        assert (await slow.get(Booking, pending_id)).status == "pending"
        first = await booking_status.update_booking_status(
            fast, pending_id, "confirmed", only_from="pending"
        )
        await fast.commit()
        assert first.email_action == "approval"
        with pytest.raises(BookingError) as exc:
            await booking_status.update_booking_status(
                slow, pending_id, "confirmed", only_from="pending"
            )
        assert exc.value.status_code == 409


async def test_cancel_sees_a_cancel_made_meanwhile(pending_id) -> None:
    async with AsyncSessionLocal() as slow, AsyncSessionLocal() as fast:
        await slow.get(Booking, pending_id)
        await booking_cancel.cancel_booking(fast, pending_id, admin_user_id=1)
        await fast.commit()
        with pytest.raises(BookingError):
            await booking_cancel.cancel_booking(slow, pending_id, admin_user_id=1)

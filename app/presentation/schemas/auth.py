"""Auth request/response schemas."""

from datetime import UTC, datetime

from pydantic import BaseModel, EmailStr, Field, field_validator


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1)


class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=1000)
    email: EmailStr
    password: str = Field(min_length=8, max_length=255)
    phone: str | None = None


class RegisterPendingOut(BaseModel):
    email: EmailStr
    verification_required: bool = True
    message: str = "Verification code sent"


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    token: str
    password: str = Field(min_length=8, max_length=255)


class UserOut(BaseModel):
    id: int
    name: str
    email: str | None
    phone: str | None = None
    role: str

    model_config = {"from_attributes": True}


class MessageOut(BaseModel):
    message: str


class LocationIn(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy: float | None = Field(default=None, ge=0, le=50_000_000)  # metres


class AdminLoginRequest(LoginRequest):
    # Optional only so that a missing location gets a readable answer.
    location: LocationIn | None = None


class AdminWebLoginRequest(AdminLoginRequest):
    remember: bool = True


class DeviceLoginRequest(AdminLoginRequest):
    device_name: str = Field(min_length=1, max_length=120)


class DeviceLoginOut(BaseModel):
    token: str
    user: UserOut


class DeviceOut(BaseModel):
    id: int
    name: str
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime | None
    kind: str
    ip: str | None
    latitude: float | None
    longitude: float | None
    accuracy_m: int | None
    located_at: datetime | None
    is_current: bool = False

    model_config = {"from_attributes": True}

    @field_validator("created_at", "last_used_at", "expires_at", "located_at")
    @classmethod
    def _naive_utc(cls, value: datetime | None) -> datetime | None:
        # Stored as naive UTC; mark it so clients show local time.
        return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value

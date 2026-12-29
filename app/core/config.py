"""Application settings loaded from environment.

Empty environment variables are ignored (``env_ignore_empty``) so Docker
Compose can pass ``${VAR:-}`` for optional values without overriding defaults.
Secrets missing from the environment are read from ``SECRETS_DIR`` (one file
per field, e.g. ``jwt_secret``) — the Docker stack generates them on first start.
"""

import os
from functools import lru_cache
from urllib.parse import quote_plus, urlparse

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _secrets_dir() -> str | None:
    path = os.environ.get("SECRETS_DIR", "").strip()
    return path if path and os.path.isdir(path) else None


_DEFAULT_JWT_SECRET = "change-me-jwt-secret-min-32-chars-xx"
_DEFAULT_SIGNING_KEY = "change-me-success-signing-key"
_LOCAL_ENVS = frozenset({"local", "dev", "development", "test", "testing"})


def _origin(url: str) -> str:
    parsed = urlparse(url.strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        secrets_dir=_secrets_dir(),
    )

    app_name: str = "King Express Bus API"
    app_env: str = "local"
    app_debug: bool = True
    app_timezone: str = "Asia/Ho_Chi_Minh"

    # MySQL — split fields assembled into database_url
    db_connection: str = "mysql"
    db_host: str = "127.0.0.1"
    db_port: int = 3306
    db_database: str = "db_kingexpressbus"
    db_username: str = "root"
    db_password: str = ""
    # Seconds before a pooled connection is replaced. Keep it below the MySQL
    # server's wait_timeout (shared hosting often uses 60 s).
    db_pool_recycle: int = 1800

    jwt_secret: str = _DEFAULT_JWT_SECRET
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 24
    success_url_signing_key: str = _DEFAULT_SIGNING_KEY

    # Derived from frontend/API URLs when unset (see _derive_defaults).
    cookie_name: str = "keb_session"
    cookie_secure: bool | None = None
    cookie_samesite: str | None = None
    cors_origins: str = ""

    upload_root: str = "./uploads"

    # Header set by a trusted edge with the real client IP, e.g.
    # "cf-connecting-ip" behind Cloudflare (Tunnel or proxy). Only set it when
    # the API cannot be reached without passing through that edge.
    client_ip_header: str = ""
    # Fallback: reverse proxies that append to X-Forwarded-For and forward the
    # existing value (Cloudflare proxy + Traefik trusting it = 2, one proxy = 1,
    # 0 = ignore the header). Traefik without forwardedHeaders.trustedIPs
    # replaces the header with its direct peer.
    trusted_proxy_hops: int = 2

    frontend_base_url: str = "http://localhost:3000"
    # Public URL of this API as the browser sees it (cookie SameSite derivation).
    api_public_url: str = "http://localhost:8000"
    success_path_template: str = "/dat-ve/thanh-cong/{booking}"
    hotel_success_path_template: str = "/khach-san/dat-phong/thanh-cong/{booking}"
    tour_success_path_template: str = "/tour/dat-tour/thanh-cong/{booking}"

    # SePay bank-transfer automation (my.sepay.vn): VietQR + webhook.
    sepay_bank_name: str = ""  # VietQR bank short name / code / BIN, e.g. "MBBank"
    sepay_bank_account: str = ""
    sepay_account_name: str = ""  # optional, shown to the customer
    sepay_webhook_api_key: str = ""  # my.sepay.vn webhook → Security: API Key
    sepay_payment_prefix: str = "KEB"
    sepay_qr_base_url: str = "https://qr.sepay.vn/img"
    # Legacy fixed deadline, only for bookings confirmed before
    # payment_deadline_at existed.
    sepay_payment_timeout_minutes: int = 15
    # Customers cannot book online this close to departure (staff still can).
    online_booking_cutoff_minutes: int = 30
    # Bank-transfer deadline counted from admin confirmation: 6h normally,
    # 2h when the trip leaves within 24h, never later than 1h before
    # departure and never shorter than 30 minutes.
    payment_window_hours: int = 6
    payment_window_hours_near: int = 2
    payment_near_departure_hours: int = 24
    payment_cutoff_before_departure_minutes: int = 60
    payment_min_window_minutes: int = 30
    # Confirmed outside [start, end) local time (evening, night, early
    # morning): the customer has until the next noon instead of 6h / 2h.
    payment_day_start_hour: int = 9
    payment_day_end_hour: int = 17
    payment_off_hours_deadline_hour: int = 12

    mail_host: str = "smtp.gmail.com"
    mail_port: int = 587
    mail_username: str = ""
    mail_password: str = ""
    mail_use_tls: bool = True
    mail_from: str = ""  # defaults to mail_username
    mail_from_name: str = "King Express Bus"
    # Empty → web profile email, then mail_from (see mail recipients).
    admin_notify_email: str = ""
    # Local / test runs only: every mail goes here instead of to its recipients.
    # Empty → mail_from. Ignored in production.
    mail_test_recipient: str = ""
    # Reject customer emails whose domain cannot receive mail (DNS MX check).
    email_deliverability_check: bool = True
    mail_max_attempts: int = 3
    mail_queue_inline: bool = True

    # WhatsApp bot (Meta Cloud API). Without all four values the webhook
    # refuses every request. The on/off switch lives in the admin page.
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_app_secret: str = ""  # verifies X-Hub-Signature-256
    whatsapp_verify_token: str = ""  # any random string, repeated in Meta's form
    whatsapp_api_base: str = "https://graph.facebook.com/v27.0"

    openrouter_api_key: str = ""
    openrouter_api_base: str = "https://openrouter.ai/api/v1"
    # Claude, GPT and Gemini are refused by OpenRouter for requests from Vietnam,
    # where the server is.
    openrouter_model: str = "deepseek/deepseek-v4.1-flash-1214"
    openrouter_fallback_models: str = "mistralai/mistral-5-flash"  # comma-separated
    openrouter_max_tokens: int = 1000
    openrouter_timeout_seconds: float = 45

    # Above either limit the bot hands the chat to staff instead of answering.
    whatsapp_bot_daily_budget_usd: float = 2.0
    whatsapp_bot_max_replies_per_day: int = 40  # per conversation
    # Wait for the customer to finish typing several short messages.
    whatsapp_bot_reply_delay_seconds: int = 5

    @model_validator(mode="after")
    def _reject_default_secrets(self) -> "Settings":
        """Outside local/test, refuse to boot with the public default keys.

        A known JWT secret lets anyone forge an admin session (the token only
        carries the user id). The Docker entrypoint generates real secrets
        into SECRETS_DIR, so this only fires on a broken deploy.
        """
        if self.is_local:
            return self
        weak = [
            name
            for name, value, default in (
                ("JWT_SECRET", self.jwt_secret, _DEFAULT_JWT_SECRET),
                ("SUCCESS_URL_SIGNING_KEY", self.success_url_signing_key, _DEFAULT_SIGNING_KEY),
            )
            if value == default or len(value) < 32
        ]
        if weak:
            raise ValueError(
                f"{', '.join(weak)} must be set to a random value of 32+ characters "
                f"when APP_ENV={self.app_env!r} (set it or provide SECRETS_DIR)."
            )
        return self

    @model_validator(mode="after")
    def _derive_defaults(self) -> "Settings":
        site = _origin(self.frontend_base_url)
        api = _origin(self.api_public_url)
        if self.cookie_secure is None:
            self.cookie_secure = site.startswith("https://")
        if self.cookie_samesite is None:
            # The browser calls the API directly with credentials, so a
            # different host needs SameSite=None (only valid with Secure).
            cross_site = bool(site and api) and urlparse(site).hostname != urlparse(api).hostname
            self.cookie_samesite = "none" if cross_site and self.cookie_secure else "lax"
        if not self.cors_origins.strip():
            origins = [site] if site else []
            host = urlparse(site).hostname or ""
            if host and host not in ("localhost", "127.0.0.1") and host.count(".") >= 1:
                twin = host[4:] if host.startswith("www.") else f"www.{host}"
                origins.append(site.replace(f"//{host}", f"//{twin}", 1))
            self.cors_origins = ",".join(origins) or "*"
        if not self.mail_from:
            self.mail_from = self.mail_username
        return self

    @property
    def is_local(self) -> bool:
        """Local or test run, as opposed to a deployed site."""
        return self.app_env.strip().lower() in _LOCAL_ENVS

    @property
    def mail_redirect(self) -> str | None:
        """The one inbox local / test mail may reach; None on a deployed site."""
        if not self.is_local:
            return None
        return self.mail_test_recipient.strip() or self.mail_from

    @property
    def database_url(self) -> str:
        """Async SQLAlchemy URL built from DB_* fields."""
        user = quote_plus(self.db_username)
        password = quote_plus(self.db_password)
        return (
            f"mysql+aiomysql://{user}:{password}"
            f"@{self.db_host}:{self.db_port}/{self.db_database}"
            f"?charset=utf8mb4"
        )

    @property
    def cors_origin_list(self) -> list[str]:
        parts = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        return parts

    @property
    def cors_allows_all(self) -> bool:
        return "*" in self.cors_origin_list

    @property
    def whatsapp_enabled(self) -> bool:
        return all(
            v.strip()
            for v in (
                self.whatsapp_access_token,
                self.whatsapp_phone_number_id,
                self.whatsapp_app_secret,
                self.whatsapp_verify_token,
            )
        )

    @property
    def sepay_enabled(self) -> bool:
        """Bank-transfer payment is usable only with bank info + webhook key."""
        return bool(
            self.sepay_bank_name.strip()
            and self.sepay_bank_account.strip()
            and self.sepay_webhook_api_key.strip()
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()

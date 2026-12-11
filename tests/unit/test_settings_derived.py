"""Settings derive cookie/CORS/mail defaults so Docker needs few variables."""

from __future__ import annotations

from app.core.config import Settings as _Settings


def Settings(**kwargs) -> _Settings:  # noqa: N802 - mirrors the class name
    """Ignore the developer's local dotenv file."""
    kwargs.setdefault("_env_file", None)
    return _Settings(**kwargs)


def test_cross_site_https_uses_samesite_none_and_www_cors() -> None:
    s = Settings(
        frontend_base_url="https://kingexpressbus.com",
        api_public_url="https://api-kingexpressbus.minhlong03.site",
    )
    assert s.cookie_secure is True
    assert s.cookie_samesite == "none"
    assert s.cors_origin_list == [
        "https://kingexpressbus.com",
        "https://www.kingexpressbus.com",
    ]


def test_local_http_defaults() -> None:
    s = Settings(
        frontend_base_url="http://localhost:3000",
        api_public_url="http://localhost:8000",
    )
    assert s.cookie_secure is False
    assert s.cookie_samesite == "lax"
    assert s.cors_origin_list == ["http://localhost:3000"]


def test_explicit_values_win() -> None:
    s = Settings(
        frontend_base_url="https://kingexpressbus.com",
        cookie_secure=False,
        cookie_samesite="strict",
        cors_origins="*",
        mail_username="bot@x.com",
        mail_from="hello@x.com",
    )
    assert s.cookie_secure is False
    assert s.cookie_samesite == "strict"
    assert s.cors_allows_all
    assert s.mail_from == "hello@x.com"


def test_mail_from_defaults_to_username() -> None:
    assert Settings(mail_username="bot@x.com").mail_from == "bot@x.com"


def test_empty_env_is_ignored(monkeypatch) -> None:
    monkeypatch.setenv("JWT_EXPIRE_MINUTES", "")
    monkeypatch.setenv("SEPAY_PAYMENT_PREFIX", "")
    s = Settings()
    assert s.jwt_expire_minutes == 60 * 24
    assert s.sepay_payment_prefix == "KEB"


def test_secrets_dir_supplies_missing_secrets(tmp_path, monkeypatch) -> None:
    (tmp_path / "jwt_secret").write_text("from-file-secret", encoding="utf-8")
    monkeypatch.delenv("JWT_SECRET", raising=False)
    s = Settings(_secrets_dir=str(tmp_path))
    assert s.jwt_secret == "from-file-secret"

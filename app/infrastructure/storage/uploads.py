"""Upload staging scoped by authenticated admin user_id."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import uuid
from base64 import urlsafe_b64decode, urlsafe_b64encode
from pathlib import Path

from fastapi import HTTPException, UploadFile, status
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from app.core.config import Settings

_TMP = "admin-tmp"
# Admin uploads are images only. SVG/HTML are excluded: served from the site
# origin they would run script (stored XSS).
ALLOWED_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "gif", "webp", "avif", "ico"})
PUBLIC_PATH = "/uploads"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
# Commit targets: lowercase folder names, optionally nested ("hotel-rooms").
_TARGET_DIR_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*$")


class PublicUploads(StaticFiles):
    """Committed images, readable by anyone. Staged files and non-images are 404."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        file = Path(path)
        if _TMP in file.parts or file.suffix.lstrip(".").lower() not in ALLOWED_EXTENSIONS:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "public, max-age=86400"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def public_url(settings: Settings, path: str) -> str:
    """Full address: the website and the API are on different hosts."""
    return f"{settings.api_public_url.rstrip('/')}{PUBLIC_PATH}/{path}"


def _safe_target_dir(root: Path, target_directory: str) -> tuple[str, Path]:
    """Validate a commit folder and keep it inside the upload root."""
    target = target_directory.strip().strip("/")
    if not _TARGET_DIR_RE.fullmatch(target) or target.startswith(_TMP):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid target directory")
    root_resolved = root.resolve()
    dest_dir = (root_resolved / target).resolve()
    if not dest_dir.is_relative_to(root_resolved):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid target directory")
    return target, dest_dir


def _slug_filename(name: str) -> str:
    stem = Path(name).stem
    ext = Path(name).suffix.lstrip(".").lower() or "bin"
    stem = re.sub(r"[^\w\-]+", "-", stem.lower()).strip("-") or "file"
    return f"{stem}.{ext}"


def _sign(secret: str, payload: dict) -> str:
    raw = urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()
    sig = hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def _verify(secret: str, token: str) -> dict:
    try:
        raw, sig = token.rsplit(".", 1)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid upload token") from exc
    expected = hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Invalid upload token signature")
    return json.loads(urlsafe_b64decode(raw.encode()))


def _user_key(user_id: int) -> str:
    return f"u{user_id}"


async def stage_file(
    settings: Settings,
    *,
    user_id: int,
    file: UploadFile,
) -> str:
    root = Path(settings.upload_root)
    file_uuid = str(uuid.uuid4())
    filename = _slug_filename(file.filename or "upload.bin")
    if Path(filename).suffix.lstrip(".") not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only image files (jpg, png, gif, webp, avif, ico) are allowed",
        )
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="File too large (max 10 MB)")
    session = _user_key(user_id)
    dest_dir = root / _TMP / session / file_uuid
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / filename
    dest.write_bytes(content)
    return _sign(
        settings.jwt_secret,
        {"session": session, "uuid": file_uuid, "filename": filename},
    )


def revert_file(settings: Settings, *, user_id: int, token: str) -> None:
    payload = _verify(settings.jwt_secret, token)
    session = _user_key(user_id)
    if payload.get("session") != session:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Token does not belong to this user")
    dest_dir = Path(settings.upload_root) / _TMP / session / payload["uuid"]
    if dest_dir.exists():
        for child in dest_dir.iterdir():
            child.unlink(missing_ok=True)
        dest_dir.rmdir()


def commit_file(
    settings: Settings,
    *,
    user_id: int,
    token: str,
    target_directory: str,
) -> str:
    payload = _verify(settings.jwt_secret, token)
    session = _user_key(user_id)
    if payload.get("session") != session:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Token session mismatch during commit")
    root = Path(settings.upload_root)
    src = root / _TMP / session / payload["uuid"] / payload["filename"]
    if not src.exists():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Staged file not found")
    target_directory, dest_dir = _safe_target_dir(root, target_directory)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_name = payload["filename"]
    dest = dest_dir / dest_name
    if dest.exists():
        stem = Path(dest_name).stem
        ext = Path(dest_name).suffix
        dest = dest_dir / f"{stem}-{secrets.token_hex(3)}{ext}"
    dest.write_bytes(src.read_bytes())
    # cleanup
    for child in src.parent.iterdir():
        child.unlink(missing_ok=True)
    src.parent.rmdir()
    return f"{target_directory}/{dest.name}".replace("\\", "/")

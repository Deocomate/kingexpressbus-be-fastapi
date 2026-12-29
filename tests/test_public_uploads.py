"""Uploaded images must be reachable by website visitors."""

from pathlib import Path

import httpx
from fastapi import FastAPI

from app.core.config import Settings
from app.infrastructure.storage import uploads
from app.main import app


class _FakeUpload:
    filename = "Cabin.JPG"

    async def read(self, size: int = -1) -> bytes:
        return b"image-bytes"


def _client(root: Path) -> httpx.AsyncClient:
    site = FastAPI()
    site.mount(uploads.PUBLIC_PATH, uploads.PublicUploads(directory=root, check_dir=False))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=site), base_url="http://api.test")


async def test_committed_image_opens_at_its_returned_address(tmp_path: Path) -> None:
    settings = Settings(upload_root=str(tmp_path), api_public_url="http://api.test/")
    token = await uploads.stage_file(settings, user_id=1, file=_FakeUpload())
    path = uploads.commit_file(settings, user_id=1, token=token, target_directory="buses")

    async with _client(tmp_path) as client:
        res = await client.get(uploads.public_url(settings, path))

    assert res.status_code == 200
    assert res.content == b"image-bytes"
    assert res.headers["content-type"] == "image/jpeg"


async def test_staged_files_and_non_images_stay_private(tmp_path: Path) -> None:
    (tmp_path / "admin-tmp" / "u1").mkdir(parents=True)
    (tmp_path / "admin-tmp" / "u1" / "a.jpg").write_bytes(b"x")
    (tmp_path / "buses").mkdir()
    (tmp_path / "buses" / "a.html").write_bytes(b"x")
    (tmp_path.parent / "outside.jpg").write_bytes(b"x")

    async with _client(tmp_path) as client:
        for path in (
            "admin-tmp/u1/a.jpg",
            "buses/%2e%2e/admin-tmp/u1/a.jpg",
            "ADMIN-TMP/../admin-tmp/u1/a.jpg",
            "buses/a.html",
            "buses/",
            "%2e%2e/outside.jpg",
        ):
            assert (await client.get(f"/uploads/{path}")).status_code == 404, path


async def test_app_serves_uploads_without_the_folder() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
        assert (await client.get("/uploads/buses/missing.jpg")).status_code == 404

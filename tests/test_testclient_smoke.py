"""Synchronous TestClient check: the app starts (lifespan included) and serves its docs."""

from fastapi.testclient import TestClient

from app.core.config import get_settings


def test_app_boots_and_serves_docs(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'boot.db'}")
    get_settings.cache_clear()
    from app.main import create_app

    with TestClient(create_app()) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/docs").status_code == 200
        assert client.get("/redoc").status_code == 200
        assert client.get("/openapi.json").json()["info"]["title"]
        assert client.get("/api/v1/users/me").status_code == 401

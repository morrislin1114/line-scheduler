"""Health endpoint tests for GET and HEAD."""

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "test_secret")
    monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", "test_token")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "health.db"))
    monkeypatch.setenv("SKIP_SIGNATURE_VERIFY", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.delenv("PUSH_API_KEY", raising=False)

    import app.config as config_mod
    import app.main as main_mod
    import app.storage as storage_mod

    importlib.reload(config_mod)
    importlib.reload(storage_mod)
    importlib.reload(main_mod)

    return TestClient(main_mod.app)


def test_get_health_unchanged(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {
        "status": "ok",
        "db": "sqlite",
        "db_ok": "true",
        "has_secret": "true",
        "has_token": "true",
        "has_xai_key": "false",
        "has_push_api_key": False,
    }
    assert resp.content == (
        b'{"status":"ok","db":"sqlite","db_ok":"true","has_secret":"true",'
        b'"has_token":"true","has_xai_key":"false","has_push_api_key":false}'
    )


def test_head_health_ok_empty_body(client):
    resp = client.head("/health")
    assert resp.status_code == 200
    assert resp.content == b""

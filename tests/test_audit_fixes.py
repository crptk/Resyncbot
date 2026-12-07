from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.app import app
from backend.media.http_safety import validate_public_url
from config import Config


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/secret",
        "http://localhost:5000/stats",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "file:///etc/passwd",
        "ftp://example.com/file.mp4",
    ],
)
def test_ssrf_blocks_internal_and_non_http_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_public_url(bad_url)


def test_all_bot_compat_routes_registered_and_auth_gated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Config, "RESYNC_API_SECRET", "test-secret")
    client = TestClient(app)
    expected_routes = [
        "/resyncmp4",
        "/resyncmp3",
        "/resyncmedia",
        "/autoresyncmp4",
        "/autoresyncmp3",
        "/autoresyncmedia",
        "/resyncrandomfile",
        "/resyncrandommedia",
        "/loopaudio",
        "/downloadaudio",
        "/downloadvideo",
    ]
    for path in expected_routes:
        resp = client.post(path)
        assert resp.status_code == 403, f"Expected 403 for {path}, got {resp.status_code}"


def test_base_schema_contains_core_tables() -> None:
    sql = Path("database/migrations/000_base_schema.sql").read_text(encoding="utf-8")
    for table in (
        "tracks",
        "user_subscriptions",
        "user_usage",
        "user_votes",
        "tracked_servers",
        "premium_cache_refresh",
        "progress_updates",
    ):
        assert f"public.{table}" in sql

from __future__ import annotations

import asyncio
from datetime import UTC
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient

from backend.api.app import app
from backend.api.upload_utils import stream_upload_to_path
from backend.config import Config as BackendConfig
from backend.recent_usage import (
    RECENT_COMMANDS,
    get_recent_commands,
    log_recent_command,
    prune_old_commands,
)
from backend.resync_queue import DualQueueSystem
from config import Config as RootConfig


def test_single_source_config_and_no_hardcoded_secret() -> None:
    assert RootConfig is BackendConfig
    assert RootConfig.RESYNC_API_SECRET != "e2fd48a6f471431ea9e"


def test_recent_usage_utc_and_bounded() -> None:
    RECENT_COMMANDS.clear()
    log_recent_command(123, 456)
    items = get_recent_commands(minutes=5)
    assert len(items) == 1
    assert items[0]["timestamp"].tzinfo == UTC
    assert RECENT_COMMANDS.maxlen == 5000
    prune_old_commands(minutes=10)
    assert len(RECENT_COMMANDS) == 1


def test_fastapi_health_and_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(app)

    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"

    # Empty ADMIN_TOKEN -> 503 (never bypassed)
    monkeypatch.setattr(RootConfig, "ADMIN_TOKEN", "")
    assert client.get("/stats").status_code == 503

    # Configured ADMIN_TOKEN -> rejects wrong token, accepts valid header
    monkeypatch.setattr(RootConfig, "ADMIN_TOKEN", "super-secret-admin")
    assert client.get("/stats", headers={"X-Admin-Token": "wrong"}).status_code == 403
    assert client.get("/stats", headers={"X-Admin-Token": "super-secret-admin"}).status_code == 200

    # Progress endpoint requires X-Resync-Secret
    monkeypatch.setattr(RootConfig, "RESYNC_API_SECRET", "api-secret")
    assert client.get("/progress/job-1").status_code == 403


async def test_queue_worker_cancel_no_double_task_done() -> None:
    q = DualQueueSystem()
    started = asyncio.Event()

    async def slow_job() -> None:
        started.set()
        await asyncio.sleep(10)

    worker = asyncio.create_task(q._regular_worker(1))
    await q.regular_queue.put(
        __import__("backend.resync_queue", fromlist=["QueuedJob"]).QueuedJob(
            job_func=slow_job, user_id=1, job_id="j1", is_premium=False
        )
    )
    await started.wait()
    worker.cancel()
    await worker  # Should not raise ValueError: task_done() called too many times


async def test_stream_upload_enforces_limit(tmp_path: Path) -> None:
    upload = UploadFile(filename="clip.mp4", file=BytesIO(b"x" * 2048))
    dest = tmp_path / "clip.mp4"
    written = await stream_upload_to_path(upload, dest, max_bytes=4096)
    assert written == 2048
    assert dest.exists()

    big_upload = UploadFile(filename="big.mp4", file=BytesIO(b"x" * 2048))
    dest2 = tmp_path / "big.mp4"
    with pytest.raises(HTTPException) as exc_info:
        await stream_upload_to_path(big_upload, dest2, max_bytes=1024)
    assert exc_info.value.status_code == 413
    assert not dest2.exists()

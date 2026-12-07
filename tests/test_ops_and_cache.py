from __future__ import annotations

import os
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.api.app import app
from backend.media.audio_sync import build_stream_copy_remux_cmd
from backend.media.cache import MediaAnalysisCache
from backend.media.tmp_sweeper import sweep_old_tmp_files
from config import Config


def test_sweep_old_tmp_files(tmp_path: Path) -> None:
    old_file = tmp_path / "resync_old.mp4"
    fresh_file = tmp_path / "resync_fresh.mp4"
    unrelated = tmp_path / "other_old.mp4"

    old_file.write_bytes(b"old")
    fresh_file.write_bytes(b"fresh")
    unrelated.write_bytes(b"keep")

    old_mtime = time.time() - 3600
    os.utime(old_file, (old_mtime, old_mtime))
    os.utime(unrelated, (old_mtime, old_mtime))

    removed = sweep_old_tmp_files(tmp_path, max_age_seconds=1800)
    assert removed == 1
    assert not old_file.exists()
    assert fresh_file.exists()
    assert unrelated.exists()


def test_media_analysis_cache_ttl_and_eviction(tmp_path: Path) -> None:
    cache = MediaAnalysisCache(tmp_path / "cache", ttl_seconds=60, max_entries=2)
    cache.set("https://soundcloud.com/a", {"bpm": 128.0})
    cache.set("https://soundcloud.com/b", {"bpm": 140.0})
    assert cache.get("https://soundcloud.com/a") == {"bpm": 128.0}

    # Third entry evicts oldest
    time.sleep(0.01)
    cache.set("https://soundcloud.com/c", {"bpm": 150.0})
    assert len(list((tmp_path / "cache").glob("*.json"))) == 2


def test_stream_copy_remux_cmd() -> None:
    cmd = build_stream_copy_remux_cmd(
        "in.mp4",
        "in.mp3",
        "out.mp4",
        audio_offset=2.5,
        normalize=True,
    )
    assert "-c:v" in cmd and "copy" in cmd
    assert "-ss" in cmd and "2.500" in cmd
    assert "+faststart" in cmd


def test_fastapi_v2_remux_requires_secret(monkeypatch) -> None:
    monkeypatch.setattr(Config, "RESYNC_API_SECRET", "top-secret")
    client = TestClient(app)
    resp = client.post("/api/v2/remux")
    assert resp.status_code == 403

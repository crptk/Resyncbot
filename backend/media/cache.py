"""Bounded disk cache for computed BPM/beat analysis keyed by URL hash."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path


class MediaAnalysisCache:
    """JSON disk cache with TTL and max-entry eviction for BPM/beat metadata."""

    def __init__(
        self,
        cache_dir: str | Path = "data/cache/analysis",
        *,
        ttl_seconds: int = 7 * 24 * 3600,
        max_entries: int = 2000,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries

    @staticmethod
    def key_for_url(url: str) -> str:
        return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()

    def _path_for(self, key: str) -> Path:
        return self.cache_dir / f"{key}.json"

    def get(self, url: str) -> dict | None:
        path = self._path_for(self.key_for_url(url))
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            path.unlink(missing_ok=True)
            return None

        if time.time() - data.get("_cached_at", 0) > self.ttl_seconds:
            path.unlink(missing_ok=True)
            return None

        return data.get("payload")

    def set(self, url: str, payload: dict) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._path_for(self.key_for_url(url))
        record = {"_cached_at": time.time(), "payload": payload}
        path.write_text(json.dumps(record), encoding="utf-8")
        self._evict_if_needed()

    def _evict_if_needed(self) -> None:
        files = sorted(
            self.cache_dir.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
        )
        overflow = len(files) - self.max_entries
        for old_file in files[: max(0, overflow)]:
            old_file.unlink(missing_ok=True)

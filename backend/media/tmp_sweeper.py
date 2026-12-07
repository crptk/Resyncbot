"""Background sweeper for orphaned /tmp/ FFmpeg and yt-dlp files on Hetzner VPS."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

logger = logging.getLogger("ResyncBot.sweeper")

DEFAULT_PREFIXES = ("resync_", "autoresync_", "loop_", "dl_", "ytdlp_", "sfx_")


def sweep_old_tmp_files(
    tmp_dir: str | Path = "/tmp",
    *,
    max_age_seconds: int = 1800,
    prefixes: tuple[str, ...] = DEFAULT_PREFIXES,
) -> int:
    """Delete matching temp files older than max_age_seconds. Returns count removed."""
    base = Path(tmp_dir)
    if not base.is_dir():
        return 0

    now = time.time()
    removed = 0
    for entry in base.iterdir():
        if not entry.is_file():
            continue
        if prefixes and not entry.name.startswith(prefixes):
            continue
        try:
            age = now - entry.stat().st_mtime
            if age >= max_age_seconds:
                entry.unlink(missing_ok=True)
                removed += 1
        except OSError as e:
            logger.debug("Failed to sweep %s: %s", entry, e)

    if removed:
        logger.info("Swept %d orphaned temp file(s) from %s", removed, base)
    return removed


async def tmp_sweeper_loop(
    tmp_dir: str | Path = "/tmp",
    *,
    interval_seconds: int = 600,
    max_age_seconds: int = 1800,
) -> None:
    """Periodic asyncio loop to sweep orphaned temp files."""
    while True:
        try:
            await asyncio.to_thread(
                sweep_old_tmp_files,
                tmp_dir,
                max_age_seconds=max_age_seconds,
            )
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning("Temp sweeper error: %s", e)
        await asyncio.sleep(interval_seconds)

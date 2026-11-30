"""Streaming UploadFile helper to avoid buffering 100MB+ files in RAM."""

from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException, UploadFile, status

from config import Config

CHUNK_SIZE = 1024 * 1024  # 1 MiB


async def stream_upload_to_path(
    upload: UploadFile,
    dest: Path,
    max_bytes: int | None = None,
) -> int:
    """Stream an UploadFile to disk, enforcing max_bytes and returning bytes written."""
    limit = max_bytes if max_bytes is not None else Config.MAX_FILE_SIZE
    total = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with dest.open("wb") as out:
            while chunk := await upload.read(CHUNK_SIZE):
                total += len(chunk)
                if total > limit:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"File exceeds maximum size of {limit // (1024 * 1024)}MB",
                    )
                out.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    return total

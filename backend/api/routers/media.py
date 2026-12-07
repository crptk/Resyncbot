"""FastAPI v2 media processing routes (streaming uploads + CPU stream-copy remux)."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse

from backend.api.deps import require_api_secret
from backend.api.upload_utils import stream_upload_to_path
from backend.media.audio_sync import remux_audio_stream_copy

router = APIRouter(prefix="/api/v2", tags=["media-v2"], dependencies=[Depends(require_api_secret)])


def _cleanup_paths(*paths: Path) -> None:
    for p in paths:
        p.unlink(missing_ok=True)


@router.post("/remux")
async def remux_v2(
    background_tasks: BackgroundTasks,
    video: Annotated[UploadFile, File()],
    audio: Annotated[UploadFile, File()],
    audio_offset: Annotated[float, Form()] = 0.0,
    normalize: Annotated[bool, Form()] = True,
    fade_in: Annotated[float, Form()] = 0.0,
    fade_out: Annotated[float, Form()] = 0.0,
) -> FileResponse:
    """Stream-upload video + audio, remux with -c:v copy + -14 LUFS loudnorm, return MP4."""
    job_id = uuid.uuid4().hex
    tmp_dir = Path("/tmp")
    vid_path = tmp_dir / f"resync_{job_id}_in.mp4"
    aud_path = tmp_dir / f"resync_{job_id}_in.mp3"
    out_path = tmp_dir / f"resync_{job_id}_out.mp4"

    try:
        await stream_upload_to_path(video, vid_path)
        await stream_upload_to_path(audio, aud_path)
        await asyncio.to_thread(
            remux_audio_stream_copy,
            vid_path,
            aud_path,
            out_path,
            audio_offset=audio_offset,
            normalize=normalize,
            fade_in=fade_in,
            fade_out=fade_out,
        )
    except Exception:
        _cleanup_paths(vid_path, aud_path, out_path)
        raise

    background_tasks.add_task(_cleanup_paths, vid_path, aud_path, out_path)
    return FileResponse(path=str(out_path), media_type="video/mp4", filename="resynced.mp4")

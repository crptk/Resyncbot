"""FastAPI routes matching all Discord bot command endpoints (no 404s on uvicorn).

Uses constant-time X-Resync-Secret auth, streaming uploads, SSRF URL validation,
CPU HPSS percussive beat alignment, stream-copy remuxing, and MediaAnalysisCache.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse

from backend.api.deps import require_api_secret
from backend.api.upload_utils import stream_upload_to_path
from backend.media.audio_sync import (
    extract_percussive_beats,
    find_percussive_beat_offset,
    remux_audio_stream_copy,
)
from backend.media.cache import MediaAnalysisCache
from backend.media.downloaders import (
    download_audio_high_quality,
    download_audio_with_fallback,
    download_video_with_retry,
)
from backend.media.ffmpeg_ops import extract_audio_from_video, loop_audio_ffmpeg
from backend.media.http_safety import validate_public_url

router = APIRouter(tags=["bot-commands"], dependencies=[Depends(require_api_secret)])
analysis_cache = MediaAnalysisCache()


def _cleanup(*paths: Path) -> None:
    for p in paths:
        p.unlink(missing_ok=True)


def _validate_url_or_400(url: str) -> str:
    try:
        return validate_public_url(url)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@router.post("/resyncmp4")
@router.post("/resyncmp3")
async def resync_upload(
    background_tasks: BackgroundTasks,
    video: Annotated[UploadFile, File()],
    audio: Annotated[UploadFile, File()],
    audio_offset: Annotated[float, Form()] = 0.0,
    normalize: Annotated[bool, Form()] = True,
) -> FileResponse:
    job_id = uuid.uuid4().hex
    tmp = Path("/tmp")
    vid_p = tmp / f"resync_{job_id}_v.mp4"
    aud_p = tmp / f"resync_{job_id}_a.mp3"
    out_p = tmp / f"resync_{job_id}_out.mp4"
    try:
        await stream_upload_to_path(video, vid_p)
        await stream_upload_to_path(audio, aud_p)
        await asyncio.to_thread(
            remux_audio_stream_copy,
            vid_p,
            aud_p,
            out_p,
            audio_offset=audio_offset,
            normalize=normalize,
        )
    except Exception:
        _cleanup(vid_p, aud_p, out_p)
        raise
    background_tasks.add_task(_cleanup, vid_p, aud_p, out_p)
    return FileResponse(str(out_p), media_type="video/mp4", filename="resynced.mp4")


@router.post("/autoresyncmp4")
@router.post("/autoresyncmp3")
async def autoresync_upload(
    background_tasks: BackgroundTasks,
    video: Annotated[UploadFile, File()],
    audio: Annotated[UploadFile, File()],
    normalize: Annotated[bool, Form()] = True,
) -> FileResponse:
    job_id = uuid.uuid4().hex
    tmp = Path("/tmp")
    vid_p = tmp / f"autoresync_{job_id}_v.mp4"
    vid_aud_p = tmp / f"autoresync_{job_id}_va.wav"
    aud_p = tmp / f"autoresync_{job_id}_a.mp3"
    out_p = tmp / f"autoresync_{job_id}_out.mp4"
    try:
        await stream_upload_to_path(video, vid_p)
        await stream_upload_to_path(audio, aud_p)
        await asyncio.to_thread(extract_audio_from_video, str(vid_p), str(vid_aud_p))
        offset = await asyncio.to_thread(find_percussive_beat_offset, vid_aud_p, aud_p)
        await asyncio.to_thread(
            remux_audio_stream_copy,
            vid_p,
            aud_p,
            out_p,
            audio_offset=offset,
            normalize=normalize,
        )
    except Exception:
        _cleanup(vid_p, vid_aud_p, aud_p, out_p)
        raise
    background_tasks.add_task(_cleanup, vid_p, vid_aud_p, aud_p, out_p)
    return FileResponse(str(out_p), media_type="video/mp4", filename="autoresynced.mp4")


@router.post("/resyncmedia")
@router.post("/autoresyncmedia")
@router.post("/resyncrandomfile")
@router.post("/resyncrandommedia")
async def resync_media_url(
    background_tasks: BackgroundTasks,
    video_url: Annotated[str, Form()] = "",
    audio_url: Annotated[str, Form()] = "",
    auto_sync: Annotated[bool, Form()] = False,
) -> FileResponse:
    v_url = _validate_url_or_400(video_url)
    a_url = _validate_url_or_400(audio_url)
    job_id = uuid.uuid4().hex
    tmp = Path("/tmp")
    vid_p = tmp / f"resync_{job_id}_v.mp4"
    aud_p = tmp / f"resync_{job_id}_a.mp3"
    vid_aud_p = tmp / f"resync_{job_id}_va.wav"
    out_p = tmp / f"resync_{job_id}_out.mp4"
    try:
        await asyncio.to_thread(download_video_with_retry, v_url, str(vid_p))
        await asyncio.to_thread(download_audio_with_fallback, a_url, str(aud_p))
        offset = 0.0
        if auto_sync:
            await asyncio.to_thread(extract_audio_from_video, str(vid_p), str(vid_aud_p))
            offset = await asyncio.to_thread(find_percussive_beat_offset, vid_aud_p, aud_p)
        if analysis_cache.get(a_url) is None:
            beats = await asyncio.to_thread(extract_percussive_beats, aud_p)
            analysis_cache.set(a_url, {"bpm": beats.bpm, "beats": beats.beat_times[:64]})
        await asyncio.to_thread(
            remux_audio_stream_copy, vid_p, aud_p, out_p, audio_offset=offset
        )
    except Exception:
        _cleanup(vid_p, aud_p, vid_aud_p, out_p)
        raise
    background_tasks.add_task(_cleanup, vid_p, aud_p, vid_aud_p, out_p)
    return FileResponse(str(out_p), media_type="video/mp4", filename="resynced.mp4")


@router.post("/loopaudio")
async def loop_audio_route(
    background_tasks: BackgroundTasks,
    audio: Annotated[UploadFile, File()],
    loops: Annotated[int, Form()] = 2,
) -> FileResponse:
    job_id = uuid.uuid4().hex
    tmp = Path("/tmp")
    in_p = tmp / f"loop_{job_id}_in.mp3"
    out_p = tmp / f"loop_{job_id}_out.mp3"
    try:
        await stream_upload_to_path(audio, in_p)
        await asyncio.to_thread(loop_audio_ffmpeg, str(in_p), str(out_p), max(1, min(loops, 10)))
    except Exception:
        _cleanup(in_p, out_p)
        raise
    background_tasks.add_task(_cleanup, in_p, out_p)
    return FileResponse(str(out_p), media_type="audio/mpeg", filename="looped.mp3")


@router.post("/downloadaudio")
async def download_audio_route(
    background_tasks: BackgroundTasks,
    url: Annotated[str, Form()],
) -> FileResponse:
    clean_url = _validate_url_or_400(url)
    job_id = uuid.uuid4().hex
    out_p = Path("/tmp") / f"dl_{job_id}.mp3"
    try:
        await asyncio.to_thread(download_audio_high_quality, clean_url, str(out_p))
    except Exception:
        _cleanup(out_p)
        raise
    background_tasks.add_task(_cleanup, out_p)
    return FileResponse(str(out_p), media_type="audio/mpeg", filename="audio.mp3")


@router.post("/downloadvideo")
async def download_video_route(
    background_tasks: BackgroundTasks,
    url: Annotated[str, Form()],
) -> FileResponse:
    clean_url = _validate_url_or_400(url)
    job_id = uuid.uuid4().hex
    out_p = Path("/tmp") / f"dl_{job_id}.mp4"
    try:
        await asyncio.to_thread(download_video_with_retry, clean_url, str(out_p))
    except Exception:
        _cleanup(out_p)
        raise
    background_tasks.add_task(_cleanup, out_p)
    return FileResponse(str(out_p), media_type="video/mp4", filename="video.mp4")

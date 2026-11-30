"""Job progress tracking routes backed by PostgreSQL."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from backend.api.deps import require_api_secret
from backend.db import get_connection

router = APIRouter(prefix="/progress", tags=["progress"], dependencies=[Depends(require_api_secret)])


class ProgressPayload(BaseModel):
    progress: int = 0
    message: str = ""
    status: str = "running"


def _upsert_progress(job_id: str, payload: ProgressPayload) -> None:
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO progress_updates (job_id, progress, message, status, updated_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT (job_id) DO UPDATE SET
                progress = EXCLUDED.progress,
                message = EXCLUDED.message,
                status = EXCLUDED.status,
                updated_at = NOW()
            """,
            (job_id, payload.progress, payload.message, payload.status),
        )
        conn.commit()


def _get_progress(job_id: str) -> dict | None:
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT job_id, progress, message, status FROM progress_updates WHERE job_id = %s",
            (job_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {
            "job_id": row[0],
            "progress": row[1],
            "message": row[2],
            "status": row[3],
        }


@router.post("/{job_id}")
async def update_progress(job_id: str, payload: ProgressPayload) -> dict:
    await asyncio.to_thread(_upsert_progress, job_id, payload)
    return {"status": "ok", "job_id": job_id}


@router.get("/{job_id}")
async def read_progress(job_id: str) -> dict:
    data = await asyncio.to_thread(_get_progress, job_id)
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return data

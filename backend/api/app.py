"""FastAPI application entrypoint for ResyncBot backend."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.api.deps import require_admin_token
from backend.api.routers import compat, media, progress, webhooks
from backend.db import close_pool, get_connection
from backend.media.tmp_sweeper import tmp_sweeper_loop
from backend.performance_monitor import get_performance_stats


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    sweeper_task = asyncio.create_task(tmp_sweeper_loop())
    try:
        yield
    finally:
        sweeper_task.cancel()
        await asyncio.gather(sweeper_task, return_exceptions=True)
        close_pool()


app = FastAPI(
    title="ResyncBot API",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", "X-Resync-Secret", "X-Admin-Token"],
)

app.include_router(webhooks.router)
app.include_router(progress.router)
app.include_router(media.router)
app.include_router(compat.router)


@app.get("/health", tags=["system"])
async def health() -> dict:
    return {"status": "ok", "version": "2.0.0"}


@app.get("/stats", tags=["system"], dependencies=[Depends(require_admin_token)])
async def stats() -> dict:
    return await asyncio.to_thread(get_performance_stats)


def _fetch_server_count() -> int:
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM tracked_servers")
        row = cur.fetchone()
        return int(row[0]) if row else 0


@app.get("/metrics/servers", tags=["system"], dependencies=[Depends(require_admin_token)])
async def metrics_servers() -> dict:
    count = await asyncio.to_thread(_fetch_server_count)
    return {"server_count": count}

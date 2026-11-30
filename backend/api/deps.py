"""FastAPI security dependencies (constant-time comparisons, no secret logging)."""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, Query, status

from config import Config


def _secure_equals(provided: str | None, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


async def require_api_secret(
    x_resync_secret: str | None = Header(default=None, alias="X-Resync-Secret"),
) -> None:
    """Require a valid X-Resync-Secret header matching Config.RESYNC_API_SECRET."""
    if not Config.RESYNC_API_SECRET:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RESYNC_API_SECRET is not configured on the server",
        )
    if not _secure_equals(x_resync_secret, Config.RESYNC_API_SECRET):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Unauthorized",
        )


async def require_admin_token(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    token: str | None = Query(default=None),
) -> None:
    """Require a valid admin token via X-Admin-Token header (or legacy ?token= query)."""
    if not Config.ADMIN_TOKEN:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ADMIN_TOKEN is not configured on the server",
        )
    provided = x_admin_token or token
    if not _secure_equals(provided, Config.ADMIN_TOKEN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden",
        )


async def require_demo_enabled() -> None:
    """Gate public demo endpoints behind DEMO_ENABLED."""
    if not Config.DEMO_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Demo endpoints are disabled",
        )

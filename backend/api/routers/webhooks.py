"""Webhook routes (Stripe, Top.gg) with constant-time auth and no secret logging."""

from __future__ import annotations

import asyncio
import hmac
import logging

from fastapi import APIRouter, Header, HTTPException, Request, status

from backend.voting_utils import voting_manager
from config import Config

logger = logging.getLogger("ResyncBot.webhooks")
router = APIRouter(tags=["webhooks"])


@router.post("/topgg/webhook")
async def topgg_webhook(
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    if not Config.TOPGG_WEBHOOK_SECRET:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="TOPGG_WEBHOOK_SECRET is not configured",
        )
    if not authorization or not hmac.compare_digest(
        authorization.encode("utf-8"),
        Config.TOPGG_WEBHOOK_SECRET.encode("utf-8"),
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")

    payload = await request.json()
    user_id = payload.get("user")
    if not user_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing user")

    await asyncio.to_thread(voting_manager.record_vote, int(user_id))
    logger.info("Recorded Top.gg vote for user %s", user_id)
    return {"status": "ok"}


@router.post("/stripe/webhook")
async def stripe_webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
) -> dict:
    if not Config.STRIPE_WEBHOOK_SECRET:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="STRIPE_WEBHOOK_SECRET is not configured",
        )
    if not stripe_signature:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Missing Stripe-Signature"
        )

    from backend.stripe_handler import stripe_handler

    payload = await request.body()
    result, status_code = await asyncio.to_thread(
        stripe_handler.handle_webhook, payload, stripe_signature
    )
    if status_code >= 400:
        raise HTTPException(status_code=status_code, detail=result)
    return result if isinstance(result, dict) else {"status": "ok"}

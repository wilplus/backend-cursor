"""Ask the separate AI app for the bubble and the generated clip.

This app stores the recording. The AI app owns speech generation. When
AI_APP_URL is unset, or the call fails, the answer has no bubble and no clip.
Nothing is invented here.
"""
from __future__ import annotations

import logging
import os
import uuid

import httpx

from services.authorized_provider import (
    AuthorizedProviderAdapter,
    ProviderCoordinates,
    authorize_protected_generation,
    protected_provider_scope,
)
from services.db import db
from services.processing_authorization import (
    ProcessingAuthorizationError,
    ProcessingAuthorizationService,
)

logger = logging.getLogger(__name__)
EMPTY = {"bubble": None, "clip_base64": None, "clip_type": None}


def ask_ai_app(audio: bytes, content_type: str, user_id: str) -> dict:
    base = (os.getenv("AI_APP_URL") or "").strip().rstrip("/")
    if not base or not audio:
        return dict(EMPTY)
    try:
        return _ask_authorized(base, audio, content_type, user_id)
    except (httpx.HTTPError, ProcessingAuthorizationError, OSError, ValueError):
        logger.exception("the AI app did not return a drill")
        return dict(EMPTY)


def _ask_authorized(base: str, audio: bytes, content_type: str, user_id: str) -> dict:
    service = ProcessingAuthorizationService(db)
    if not service.enforced:
        return _post_drill(base, audio, content_type)
    principal = service.resolve_acquisition_principal(user_id, user_id=user_id)
    service.require_current(principal, operation="ai_conversation")
    adapter = AuthorizedProviderAdapter(
        db, ProviderCoordinates(principal, None, None), authorization=service)
    with protected_provider_scope(adapter, idempotency_prefix=f"ai-app:{uuid.uuid4()}"):
        authorize_protected_generation("ai-app", provider="ai_app")
        return _post_drill(base, audio, content_type)


def _post_drill(base: str, audio: bytes, content_type: str) -> dict:
    response = httpx.post(
        f"{base}/drill",
        files={"audio": ("recording.webm", audio, content_type or "application/octet-stream")},
        timeout=30.0,
    )
    response.raise_for_status()
    return _drill_from(response.json())


def _drill_from(payload: object) -> dict:
    if not isinstance(payload, dict):
        return dict(EMPTY)
    bubble = payload.get("bubble")
    clip = payload.get("clip_base64")
    clip_type = payload.get("clip_type")
    return {
        "bubble": bubble.strip() if isinstance(bubble, str) and bubble.strip() else None,
        "clip_base64": clip if isinstance(clip, str) and clip else None,
        "clip_type": clip_type if isinstance(clip_type, str) and clip_type else "audio/mpeg",
    }

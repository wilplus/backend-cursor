"""Ask Grok voice to speak one line. The key stays in the environment."""

from __future__ import annotations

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
from services.processing_authorization import ProcessingAuthorizationService
from services.project_repository import ProjectRepository

TTS_URL = "https://api.x.ai/v1/tts"


class GrokVoiceMissing(Exception):
    """The worker has no Grok voice key, or Grok returned no audio."""


VOICE_URL = "https://api.x.ai/v1/custom-voices"


def speak(text: str, *, voice_id: str, pattern: str | None = None) -> bytes:
    key = (os.getenv("XAI_API_KEY") or "").strip()
    if not key or not voice_id or not text.strip():
        raise GrokVoiceMissing("grok voice is not configured")
    spoken = _spoken(text, pattern)
    response = httpx.post(
        TTS_URL,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={
            "text": spoken,
            "voice_id": voice_id,
            "language": "en",
            "speed": 0.9 if pattern == "final_fall" else 1.0,
        },
        timeout=30.0,
    )
    response.raise_for_status()
    if not response.content:
        raise GrokVoiceMissing("grok voice returned no audio")
    return response.content


def create_voice(reference: bytes) -> str:
    key = (os.getenv("XAI_API_KEY") or "").strip()
    if not key or not reference:
        raise GrokVoiceMissing("grok voice is not configured")
    response = httpx.post(
        VOICE_URL,
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("reference.wav", reference, "audio/wav")},
        data={"language": "en", "name": "speaker"},
        timeout=60.0,
    )
    response.raise_for_status()
    voice_id = (response.json() or {}).get("voice_id")
    if not voice_id:
        raise GrokVoiceMissing("grok voice returned no voice")
    return str(voice_id)


def speak_for(user_id: str, text: str, pattern: str | None, voice_id: str) -> bytes:
    service = ProcessingAuthorizationService(db)
    if not service.enforced:
        return speak(text, voice_id=voice_id, pattern=pattern)
    owner = ProjectRepository(db).owner_for_user(user_id)
    principal = service.resolve_acquisition_principal(owner.id, user_id=user_id)
    service.require_current(principal, operation="recording")
    adapter = AuthorizedProviderAdapter(
        db, ProviderCoordinates(principal, None, None), authorization=service
    )
    with protected_provider_scope(adapter, idempotency_prefix=f"grok:{uuid.uuid4()}"):
        authorization, permit = authorize_protected_generation("grok-voice", provider="xai")
        return _speak_recorded(authorization, permit, text, pattern, voice_id)


def clone_for(user_id: str, reference: bytes) -> str:
    service = ProcessingAuthorizationService(db)
    if not service.enforced:
        return create_voice(reference)
    owner = ProjectRepository(db).owner_for_user(user_id)
    principal = service.resolve_acquisition_principal(owner.id, user_id=user_id)
    service.require_current(principal, operation="recording")
    adapter = AuthorizedProviderAdapter(
        db, ProviderCoordinates(principal, None, None), authorization=service
    )
    with protected_provider_scope(adapter, idempotency_prefix=f"grok-voice:{uuid.uuid4()}"):
        authorization, permit = authorize_protected_generation("grok-voice", provider="xai")
        return _clone_recorded(authorization, permit, reference)


def _clone_recorded(authorization, permit, reference: bytes) -> str:
    try:
        voice_id = create_voice(reference)
    except Exception:
        if authorization:
            authorization.record_provider_event(permit, "failed", error_code="grok_voice")
        raise
    if authorization:
        authorization.record_provider_event(permit, "completed")
    return voice_id


def _speak_recorded(authorization, permit, text: str, pattern: str | None, voice_id: str) -> bytes:
    try:
        audio = speak(text, voice_id=voice_id, pattern=pattern)
    except Exception:
        if authorization:
            authorization.record_provider_event(permit, "failed", error_code="grok_voice")
        raise
    if authorization:
        authorization.record_provider_event(permit, "completed")
    return audio


def _spoken(text: str, pattern: str | None) -> str:
    words = text.strip().split()
    if pattern != "final_fall" or not words:
        return text.strip()
    words[-1] = f"<slow>{words[-1]}</slow>"
    return " ".join(words)

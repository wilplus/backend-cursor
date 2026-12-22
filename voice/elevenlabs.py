"""One clean reference file of the speaker, made once at enrollment.

ElevenLabs clones the joined enrollment lines, reads one text, and the clone is
deleted at once. The person never hears ElevenLabs: an open model clones the
voice from this file and makes every clip. The key stays in the environment.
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
from services.processing_authorization import ProcessingAuthorizationService
from services.project_repository import ProjectRepository
from voice.settings import load

API = "https://api.elevenlabs.io/v1"
logger = logging.getLogger(__name__)


class ReferenceMissing(Exception):
    """ElevenLabs is not configured, or it returned no voice or no audio."""

    code = "voice_unavailable"


def _headers() -> dict[str, str]:
    key = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
    if not key:
        raise ReferenceMissing("elevenlabs is not configured")
    return {"xi-api-key": key}


def make_reference(sample: bytes, text: str) -> bytes:
    """Clone from one joined sample, read the text once, then delete the clone."""
    if not sample or not text.strip():
        raise ReferenceMissing("nothing to clone")
    headers = _headers()
    voice_id = _add_voice(headers, sample)
    try:
        return _speak(headers, voice_id, text)
    finally:
        _delete_voice(headers, voice_id)


def _add_voice(headers: dict[str, str], sample: bytes) -> str:
    # ElevenLabs refuses any sample under 4.6 s, so the lines go as one file.
    response = httpx.post(
        f"{API}/voices/add",
        headers=headers,
        files=[("files", ("enrollment.wav", sample, "audio/wav"))],
        data={"name": f"willab-{uuid.uuid4().hex[:8]}", "remove_background_noise": "true"},
        timeout=120.0,
    )
    response.raise_for_status()
    voice_id = (response.json() or {}).get("voice_id")
    if not voice_id:
        raise ReferenceMissing("elevenlabs returned no voice")
    return str(voice_id)


def _speak(headers: dict[str, str], voice_id: str, text: str) -> bytes:
    response = httpx.post(
        f"{API}/text-to-speech/{voice_id}",
        params={"output_format": "mp3_44100_128"},
        headers=headers,
        json={"text": text, "model_id": load()["elevenlabs"]["model_id"]},
        timeout=120.0,
    )
    response.raise_for_status()
    if not response.content:
        raise ReferenceMissing("elevenlabs returned no audio")
    return response.content


def _delete_voice(headers: dict[str, str], voice_id: str) -> None:
    for _ in range(3):
        try:
            if httpx.delete(f"{API}/voices/{voice_id}", headers=headers, timeout=30.0).status_code < 300:
                return
        except httpx.HTTPError:
            continue
    logger.error("elevenlabs voice %s was not deleted", voice_id)


def reference_for(user_id: str, sample: bytes, text: str) -> bytes:
    """The reference file, through processing authorization like every provider call."""
    service = ProcessingAuthorizationService(db)
    if not service.enforced:
        return make_reference(sample, text)
    owner = ProjectRepository(db).owner_for_user(user_id)
    principal = service.resolve_acquisition_principal(owner.id, user_id=user_id)
    service.require_current(principal, operation="recording")
    adapter = AuthorizedProviderAdapter(
        db, ProviderCoordinates(principal, None, None), authorization=service
    )
    with protected_provider_scope(adapter, idempotency_prefix=f"elevenlabs:{uuid.uuid4()}"):
        authorization, permit = authorize_protected_generation(
            "voice-reference", provider="elevenlabs"
        )
        try:
            audio = make_reference(sample, text)
        except Exception:
            if authorization:
                authorization.record_provider_event(permit, "failed", error_code="elevenlabs")
            raise
        if authorization:
            authorization.record_provider_event(permit, "completed")
        return audio

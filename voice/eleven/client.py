"""ElevenLabs calls. Paths follow the current API docs.

Voice changer is POST /v1/voice-changer/{voice_id}.
Clone upload field is files.
"""

from __future__ import annotations

import os

import httpx

from voice.settings import load


class ElevenMissing(Exception):
    code = "voice_unavailable"


def _key() -> str:
    key = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
    if not key:
        raise ElevenMissing("voice_unavailable")
    return key


def _base() -> str:
    configured = (os.getenv("ELEVENLABS_API_BASE") or "").strip().rstrip("/")
    return configured or load()["eleven"]["base_url"]


def _headers() -> dict:
    return {"xi-api-key": _key()}


def clone(name: str, files: list[tuple[str, bytes]]) -> str:
    cfg = load()["eleven"]
    multipart = [("files", (filename, body, "audio/wav")) for filename, body in files]
    response = httpx.post(
        _base() + cfg["clone_path"],
        headers=_headers(),
        data={"name": name, "remove_background_noise": "true"},
        files=multipart,
        timeout=60,
    )
    response.raise_for_status()
    return response.json()["voice_id"]


def speak(voice_id: str, text: str) -> bytes:
    cfg = load()["eleven"]
    url = _base() + cfg["tts_path"].format(voice_id=voice_id)
    response = httpx.post(
        url,
        headers=_headers(),
        params={"output_format": cfg["output_format"]},
        json={"text": text, "model_id": cfg["tts_model"]},
        timeout=60,
    )
    response.raise_for_status()
    return response.content


def change(voice_id: str, audio: bytes, seed: int | None = None) -> bytes:
    cfg = load()["eleven"]
    url = _base() + cfg["sts_path"].format(voice_id=voice_id)
    data = {"model_id": cfg["sts_model"], "remove_background_noise": "true"}
    if seed is not None:
        data["seed"] = str(seed)
    response = httpx.post(
        url,
        headers=_headers(),
        params={"output_format": cfg["output_format"]},
        data=data,
        files={"audio": ("take.wav", audio, "audio/wav")},
        timeout=60,
    )
    response.raise_for_status()
    return response.content


def delete_voice(voice_id: str) -> None:
    cfg = load()["eleven"]
    url = _base() + cfg["delete_path"].format(voice_id=voice_id)
    response = httpx.delete(url, headers=_headers(), timeout=30)
    response.raise_for_status()

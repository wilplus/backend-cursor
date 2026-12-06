"""Convert an authorized coach demonstration into the Take owner's AI voice."""
from __future__ import annotations

import base64
import hashlib
import logging
import math
from typing import Any

from config import Config
from services import ai_voice_clip, ai_voice_clone, ai_voice_limits, intervention_vv
from services.ai_voice_language import normalize
from services.ai_voice_validator import _tokens, validate
from services.audio_metrics import SAMPLE_RATE, decode_audio_to_pcm
from services.authorized_provider import ProviderCoordinates, protected_provider_scope
from services.authorized_voice_provider import AuthorizedVoiceProvider
from services.elevenlabs_client import VoiceProviderError
from services.refusal import Refusal
from services.take_door import practice_allowed

SOURCE = "elevenlabs_coach"
_MAX_DEMO_SECONDS = 15
logger = logging.getLogger(__name__)


def _speaker_voice(database: Any, take: dict) -> str:
    owner = str(take["user_id"])
    if (not ai_voice_clone.available_to(owner)
            or ai_voice_clip._practice_allowed(database, take["principal"])
            or not practice_allowed(database, take["id"])
            or not (voice_id := ai_voice_clone.voice_for(database, owner))):
        raise Refusal("SPEAKER_VOICE_UNAVAILABLE", "This speaker needs an active AI voice to generate this example.", 409)
    return voice_id


def _voice_fingerprint(voice_id: str) -> str:
    return hashlib.sha256(voice_id.encode()).hexdigest()


def current(database: Any, take: dict, audio_object_id: str, example: dict) -> bool:
    """A saved voice example stays playable only under its original voice and source."""
    if example.get("source_audio_object_id") != audio_object_id:
        return False
    try:
        return example.get("speaker_voice_fingerprint") == _voice_fingerprint(_speaker_voice(database, take))
    except Refusal:
        return False


def _speech(adapter: Any, audio: bytes, filename: str, user: str, take_id: str, purpose: str) -> dict:
    return adapter.transcribe_audio(
        audio, filename, usage_surface=purpose, usage_user_id=user, usage_session_id=take_id,
    ) or {}


def _apply_direction(adapter: Any, signal: Any, direction: str, heard: dict) -> Any:
    if not direction:
        return signal
    from services.llm import chat_complete
    from services.llm_config import SPEC_TRAINING_DELIVERY

    with protected_provider_scope(adapter, idempotency_prefix="coach-feedforward-direction"):
        result = chat_complete(spec=SPEC_TRAINING_DELIVERY, system=intervention_vv.DELIVERY_PROMPT,
                               user=direction, surface="coach_feedforward_direction")
    controls = intervention_vv.parse_delivery(result.text if result else None)
    if not controls:
        raise Refusal("DELIVERY_DIRECTION_UNAVAILABLE", "Describe a change in pace, pauses, pitch or loudness.", 422)
    adjusted = intervention_vv.guide(signal, {"pitch_end_sign": 0.0, **controls}, heard.get("words"))
    if adjusted is None or not 0 < len(adjusted) <= Config.AI_VOICE_MAX_CLIP_SECONDS * SAMPLE_RATE:
        raise Refusal("DELIVERY_DIRECTION_UNAVAILABLE", "Try a shorter coach recording or a smaller delivery change.", 422)
    return adjusted


def render(database: Any, curator: str, take: dict, audio_object_id: str, words: list[dict],
           demo: dict, direction: str) -> dict:
    from services.authorized_provider import AuthorizedProviderAdapter
    from services.founder_clip_chat import _founder_adapter
    from services.speaking_calibration import REVOICE_CREDITS

    owner, take_id = str(take["user_id"]), str(take["id"])
    voice_id = _speaker_voice(database, take)
    if ai_voice_limits.clip_refusal(database, owner, characters=REVOICE_CREDITS):
        raise Refusal("AI_VOICE_LIMIT", "The AI voice has reached a usage limit.", 429)
    coach = _founder_adapter(database, curator, "recording")
    signal = decode_audio_to_pcm(base64.b64decode(demo["audio"], validate=True),
                                 max_seconds=_MAX_DEMO_SECONDS + 1)
    if signal is None or not SAMPLE_RATE // 2 <= len(signal) <= SAMPLE_RATE * (_MAX_DEMO_SECONDS + 0.5):
        raise Refusal("COACH_AUDIO_UNAVAILABLE", "Record the selected words in a clip up to 15 seconds.", 422)

    expected = _tokens(" ".join(word["text"] for word in words))
    heard = _speech(coach, intervention_vv._wav_bytes(signal), "coach.wav", curator, take_id, "coach_feedforward_input")
    language = normalize(heard.get("language"))
    if not expected or _tokens(str(heard.get("text") or "")) != expected:
        raise Refusal("COACH_WORDS_CHANGED", "Record the selected words exactly, using your intended delivery.", 422)
    if not language:
        raise Refusal("COACH_LANGUAGE_UNAVAILABLE", "This voice example needs a verified English or Polish recording.", 422)
    guide = _apply_direction(coach, signal, direction, heard)

    # The recording belongs to the coach; the output identity belongs to the speaker.
    coach.authorization.require_current(coach.coordinates.acquisition_principal_id, operation="recording")
    if _speaker_voice(database, take) != voice_id:
        raise Refusal("SPEAKER_VOICE_UNAVAILABLE", "The speaker’s AI voice changed. Try again.", 409)
    coordinates = ProviderCoordinates(take["principal"], take_id, str(take["recording_id"]))
    voice = AuthorizedVoiceProvider(database, coordinates, authorization=coach.authorization)
    try:
        spoken = voice.convert(owner_key=owner, voice_id=voice_id, audio=intervention_vv._wav_bytes(guide),
                               filename="coach-delivery.wav", content_type="audio/wav", coach_demo=True)
    except VoiceProviderError as error:
        logger.info("coach feedforward provider refused kind=%s", error.kind)
        raise Refusal("COACH_VOICE_RENDER_FAILED", "The speaker’s voice could not be generated. Try again.", 503) from error

    speaker = AuthorizedProviderAdapter(database, coordinates, authorization=coach.authorization)
    rendered = _speech(speaker, spoken.audio, "speaker.mp3", owner, take_id, "coach_feedforward_output")
    checked = validate(audio=spoken.audio, transcription={**rendered, "transcript": rendered.get("text")},
                       spoken_words=expected, exercise=None, original_wpm=None,
                       original_duration_s=len(guide) / SAMPLE_RATE,
                       decode=lambda audio: decode_audio_to_pcm(audio, max_seconds=math.ceil(Config.AI_VOICE_MAX_CLIP_SECONDS) + 1),
                       language=language)
    if not checked["passed"] or checked["measurements"].get("word_error_rate") != 0.0:
        raise Refusal("COACH_VOICE_CHECK_FAILED", "The generated audio didn’t pass its delivery and wording checks. Try again.", 422)
    return {
        "source": SOURCE, "source_audio_object_id": audio_object_id,
        "speaker_voice_fingerprint": _voice_fingerprint(voice_id),
        "duration_ms": round(checked["measurements"]["duration_s"] * 1000),
        "model": Config.ELEVENLABS_STS_MODEL_ID, "delivery_direction": direction,
        "audio": base64.b64encode(spoken.audio).decode("ascii"), "content_type": "audio/mpeg",
        "coach_demo": demo,
    }

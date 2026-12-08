"""Convert an authorized coach demonstration into the Take owner's AI voice."""
from __future__ import annotations

import base64
import hashlib
import logging
import math
import subprocess
from typing import Any

from config import Config
from services import ai_voice_clip, ai_voice_clone, ai_voice_limits, intervention_vv
from services.ai_voice_language import normalize
from services.ai_voice_validator import _tokens, validate
from services.audio_metrics import SAMPLE_RATE, _resolve_ffmpeg_executable, decode_audio_to_pcm
from services.authorized_provider import ProviderCoordinates, protected_provider_scope
from services.authorized_voice_provider import AuthorizedVoiceProvider
from services.elevenlabs_client import VoiceProviderError
from services.processing_authorization import ProcessingAuthorizationService
from services.refusal import Refusal
from services.take_door import practice_allowed

SOURCE = "elevenlabs_coach"
_MAX_DEMO_SECONDS = 15
_WRITTEN_PLAYBACK_PEAK = 0.50
_WRITTEN_PLAYBACK_MAX_GAIN = 2.5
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


def direction_controls(adapter: Any, direction: str) -> dict:
    from services.llm import chat_complete
    from services.llm_config import SPEC_TRAINING_DELIVERY

    with protected_provider_scope(adapter, idempotency_prefix="coach-feedforward-direction"):
        result = chat_complete(spec=SPEC_TRAINING_DELIVERY, system=intervention_vv.DELIVERY_PROMPT,
                               user=direction, surface="coach_feedforward_direction")
    controls = intervention_vv.parse_delivery(result.text if result else None)
    if not controls:
        raise Refusal("DELIVERY_DIRECTION_UNAVAILABLE", "Describe a change in pace, pauses, pitch or loudness.", 422)
    return controls


def word_gaps(words):
    return [(index, right["start"] - left["end"])
            for index, (left, right) in enumerate(zip(words, words[1:]), start=1)
            if isinstance(left.get("end"), (int, float)) and isinstance(right.get("start"), (int, float))
            and right["start"] > left["end"]]


def _trim_recording_edges(signal, words):
    if not words:
        return signal, words
    first, last = words[0].get("start"), words[-1].get("end")
    if not isinstance(first, (int, float)) or not isinstance(last, (int, float)) or not 0 <= first < last <= len(signal) / SAMPLE_RATE:
        return signal, words
    start = max(0, math.floor((first - .08) * SAMPLE_RATE))
    end = min(len(signal), math.ceil((last + .12) * SAMPLE_RATE))
    offset = start / SAMPLE_RATE
    return signal[start:end], [{key: value - offset if key in ("start", "end") and isinstance(value, (int, float)) else value
                                for key, value in word.items()} for word in words]


def _apply_controls(signal, controls, words, original_seconds=None):
    if not controls:
        return signal
    plan = {"pitch_end_sign": 0.0, **controls}
    if original_seconds:
        seconds = len(signal) / SAMPLE_RATE
        if "pace_ratio" in controls:
            target = original_seconds / controls["pace_ratio"]
            plan["pace_ratio"] = min(1.25, max(.75, seconds / target))
        if "pause_share" in controls:
            longest = max((gap for _, gap in word_gaps(words or [])), default=0)
            extra = max(0, original_seconds * controls["pause_share"] - longest)
            plan["pause_share"] = min(.10, extra / seconds)
        if all(abs(value - (1.0 if key == "pace_ratio" else 0.0)) < 1e-6 for key, value in plan.items()):
            return signal
    adjusted = intervention_vv.guide(signal, plan, words)
    if adjusted is None or not 0 < len(adjusted) <= Config.AI_VOICE_MAX_CLIP_SECONDS * SAMPLE_RATE:
        raise Refusal("DELIVERY_DIRECTION_UNAVAILABLE", "Try a shorter coach recording or a smaller delivery change.", 422)
    return adjusted


def read_demo(database, curator, take, words, demo):
    from services.founder_clip_chat import _founder_adapter

    take_id = str(take["id"])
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
    return coach, signal, heard, language


def render(database: Any, curator: str, take: dict, audio_object_id: str, words: list[dict],
           demo: dict, direction: str, *, controls: dict | None = None, original_seconds: float | None = None) -> dict:
    from services.speaking_calibration import REVOICE_CREDITS

    owner, take_id = str(take["user_id"]), str(take["id"])
    voice_id = _speaker_voice(database, take)
    if ai_voice_limits.clip_refusal(database, owner, characters=REVOICE_CREDITS):
        raise Refusal("AI_VOICE_LIMIT", "The AI voice has reached a usage limit.", 429)
    coach, signal, heard, language = read_demo(database, curator, take, words, demo)
    if controls is None:
        controls = direction_controls(coach, direction) if direction else {}
    timestamps = heard.get("words")
    if original_seconds:
        signal, timestamps = _trim_recording_edges(signal, timestamps)
    guide = _apply_controls(signal, controls, timestamps, original_seconds)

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

    duration = _check_output(database, take, words, spoken.audio, language, len(guide) / SAMPLE_RATE, coach.authorization)
    if _speaker_voice(database, take) != voice_id:
        raise Refusal("SPEAKER_VOICE_UNAVAILABLE", "The speaker’s AI voice changed. Try again.", 409)
    return {
        "source": SOURCE, "source_audio_object_id": audio_object_id,
        "speaker_voice_fingerprint": _voice_fingerprint(voice_id),
        "duration_ms": duration,
        "model": Config.ELEVENLABS_STS_MODEL_ID, "delivery_direction": direction,
        "audio": base64.b64encode(spoken.audio).decode("ascii"), "content_type": "audio/mpeg",
        "coach_demo": demo,
    }


def _check_output(database, take, words, audio, language, reference_seconds, authorization=None):
    from services.authorized_provider import AuthorizedProviderAdapter

    coordinates = ProviderCoordinates(take["principal"], str(take["id"]), str(take["recording_id"]))
    auth = authorization or ProcessingAuthorizationService(database, mode="enforce")
    speaker = AuthorizedProviderAdapter(database, coordinates, authorization=auth)
    rendered = _speech(speaker, audio, "speaker.mp3", str(take["user_id"]), str(take["id"]), "coach_feedforward_output")
    expected = _tokens(" ".join(word["text"] for word in words))
    # Voxtral provides no language result before synthesis.
    verified_language = language or normalize(rendered.get("language"))
    if not verified_language or _tokens(str(rendered.get("text") or "")) != expected:
        reason = "words_changed" if verified_language else "language"
        logger.info("feedforward verification refused reason=%s", reason)
        raise Refusal("COACH_VOICE_CHECK_FAILED", "The generated clip did not keep the selected words.", 422,
                      reason=reason)
    checked = validate(audio=audio, transcription={**rendered, "transcript": rendered.get("text")},
                       spoken_words=expected, exercise=None, original_wpm=None,
                       original_duration_s=reference_seconds,
                       decode=lambda value: decode_audio_to_pcm(value, max_seconds=math.ceil(Config.AI_VOICE_MAX_CLIP_SECONDS) + 1),
                       language=verified_language)
    if not checked["passed"] or checked["measurements"].get("word_error_rate") != 0.0:
        logger.info("feedforward verification refused checks=%s", checked["failed_checks"])
        raise Refusal("COACH_VOICE_CHECK_FAILED", "The generated clip failed the audio and wording checks.", 422)
    return round(checked["measurements"]["duration_s"] * 1000)


def _written_audio(voice, owner, voice_id, line, controls, original_seconds):
    try:
        spoken = voice.speak(owner_key=owner, voice_id=voice_id, body={
            "model_id": Config.ELEVENLABS_MODEL_ID, "text": line,
        })
    except VoiceProviderError as error:
        raise Refusal("COACH_VOICE_RENDER_FAILED", "The speaker’s voice could not be generated.", 503) from error
    signal = decode_audio_to_pcm(spoken.audio, max_seconds=math.ceil(Config.AI_VOICE_MAX_CLIP_SECONDS) + 1)
    if signal is None or len(signal) < SAMPLE_RATE // 2:
        raise Refusal("COACH_VOICE_CHECK_FAILED", "The provider returned no playable speech.", 422)
    # Bring quiet TTS into the playback range before applying the requested
    # loudness change. Leave headroom for that change and keep the audio checks.
    peak = float(abs(signal).max())
    if 0 < peak < _WRITTEN_PLAYBACK_PEAK:
        signal = signal * min(_WRITTEN_PLAYBACK_MAX_GAIN, _WRITTEN_PLAYBACK_PEAK / peak)
    adjusted = _apply_controls(signal, controls, None, original_seconds)
    ffmpeg = _resolve_ffmpeg_executable()
    if not ffmpeg:
        raise Refusal("COACH_VOICE_RENDER_FAILED", "Audio encoding is unavailable.", 503)
    try:
        audio = subprocess.run(
            [ffmpeg, "-v", "error", "-i", "pipe:0", "-c:a", "libmp3lame", "-f", "mp3", "pipe:1"],
            input=intervention_vv._wav_bytes(adjusted), capture_output=True, check=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise Refusal("COACH_VOICE_RENDER_FAILED", "The guided audio could not be encoded.", 503) from error
    return audio, len(adjusted) / SAMPLE_RATE


def _gentler_delivery(controls):
    return {key: (value + (1.0 if key == "pace_ratio" else 0.0)) / 2 for key, value in controls.items()}


def render_written(database, take, words, controls, original_seconds, *, retry_words=False):
    owner = str(take["user_id"])
    voice_id = _speaker_voice(database, take)
    line = " ".join(word["text"] for word in words)
    coords = ProviderCoordinates(take["principal"], str(take["id"]), str(take["recording_id"]))
    authorization = ProcessingAuthorizationService(database, mode="enforce")
    voice = AuthorizedVoiceProvider(database, coords, authorization=authorization)

    def checked_audio(delivery):
        if ai_voice_limits.clip_refusal(database, owner, characters=len(line)):
            raise Refusal("AI_VOICE_LIMIT", "The AI voice has reached a usage limit.", 429)
        audio, duration = _written_audio(voice, owner, voice_id, line, delivery, original_seconds)
        _check_output(database, take, words, audio, None, duration, authorization)
        return audio

    try:
        audio = checked_audio(controls)
    except Refusal as error:
        if not retry_words or error.body.get("reason") != "words_changed":
            raise
        if _speaker_voice(database, take) != voice_id:
            raise Refusal("SPEAKER_VOICE_UNAVAILABLE", "The speaker’s AI voice changed. Try again.", 409) from error
        # Use the same script and speaker. A milder delivery leaves more room
        # for articulation, and the second render must still pass every check.
        logger.info("feedforward retrying written preview after wording verification failed")
        audio = checked_audio(_gentler_delivery(controls))
    if _speaker_voice(database, take) != voice_id:
        raise Refusal("SPEAKER_VOICE_UNAVAILABLE", "The speaker’s AI voice changed. Try again.", 409)
    return {"audio": base64.b64encode(audio).decode("ascii"), "content_type": "audio/mpeg", "model": Config.ELEVENLABS_MODEL_ID}

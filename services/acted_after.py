"""Exact reviewed audio for one founder-owned Training moment."""
from __future__ import annotations

from hashlib import sha256
from typing import Any

from itsdangerous import BadData, URLSafeSerializer

from config import Config
from services.refusal import Refusal

_MAX_AUDIO_CHARS = 4_000_000
_KEPT = "Couldn’t open or save the pattern library. Try again."


def _signer() -> URLSafeSerializer:
    secret = Config.SUPABASE_JWT_SECRET or Config.SUPABASE_SERVICE_ROLE_KEY
    if not secret:
        raise Refusal("SERVER_ERROR", _KEPT, 503)
    return URLSafeSerializer(secret, salt="willpowerlab-training-after-v1")


def _claim(curator: str, session: str, snippet: str, line: str, audio: str, revision: int) -> list:
    return [curator, session, snippet, line, sha256(audio.encode("utf-8")).hexdigest(), revision]


def preview(result: dict, curator: str, session: str, snippet: str, revision: int) -> dict:
    audio, line = result.get("audio"), result.get("line")
    if not isinstance(audio, str) or not audio or len(audio) > _MAX_AUDIO_CHARS:
        raise Refusal("INVALID_ACTED", _KEPT, 422)
    if not isinstance(line, str):
        raise Refusal("INVALID_ACTED", _KEPT, 422)
    return {**result, "snippet_id": snippet,
            "receipt": _signer().dumps(_claim(curator, session, snippet, line, audio, revision))}


def accept(database: Any, curator: str, session: str, reviewed: Any) -> None:
    if not isinstance(reviewed, dict):
        raise Refusal("INVALID_ACTED", _KEPT, 400)
    snippet, line, audio, receipt = (reviewed.get(key) for key in ("snippet_id", "line", "audio", "receipt"))
    if (not isinstance(snippet, str) or not isinstance(line, str)
            or not isinstance(audio, str) or not isinstance(receipt, str)
            or not audio or len(audio) > _MAX_AUDIO_CHARS or len(receipt) > 8192):
        raise Refusal("INVALID_ACTED", _KEPT, 400)
    try:
        claim = _signer().loads(receipt)
    except BadData:
        claim = None
    if (not isinstance(claim, list) or len(claim) != 6 or type(claim[-1]) is not int
            or claim != _claim(curator, session, snippet, line, audio, claim[-1])):
        raise Refusal("INVALID_ACTED", _KEPT, 400)
    saved = database.client.rpc("save_training_accepted_after", {
        "p_session": session, "p_owner": curator, "p_snippet": snippet,
        "p_line": line, "p_audio": audio, "p_revision": claim[-1],
        "p_receipt_sha256": sha256(receipt.encode("utf-8")).hexdigest(),
    }).execute().data
    if saved is not True:
        raise Refusal("REVIEW_CHANGED", _KEPT, 409)


def _review_field(database: Any, curator: str, session: str, projection: str) -> Any:
    rows = (database.client.table("take_review_edits").select(projection)
            .eq("take_session_id", session).eq("user_id", curator).limit(1).execute().data or [])
    return rows[0].get("training_after") if rows else None


def read(database: Any, curator: str, session: str, snippet: str) -> dict | None:
    after = _review_field(database, curator, session, "training_after:document->training_after")
    if not isinstance(after, dict) or after.get("snippet_id") != snippet:
        return None
    return {"line": after["line"], "audio": after["audio"], "saved": True, "session_id": session}


def revision(database: Any, curator: str, session: str) -> int:
    value = _review_field(database, curator, session, "training_after:document->training_after->revision")
    return value if type(value) is int else 0


def revoice(database: Any, curator: str, session: str, recording: str | None, guide: Any) -> str:
    """Use the import's exact corpus permit for a directed ElevenLabs demo."""
    from base64 import b64decode
    from services.ai_voice_clone import available_to
    from services.audio_metrics import decode_audio_to_pcm
    from services.authorized_provider import ProviderCoordinates
    from services.authorized_voice_provider import AuthorizedVoiceProvider
    from services.elevenlabs_client import VoiceProviderError
    from services.intervention_vv import _wav
    from services.processing_authorization import CorpusImportAuthorization, ProcessingAuthorizationError

    if not isinstance(guide, str) or not guide or not isinstance(recording, str) or not recording:
        raise Refusal("INVALID_ACTED", _KEPT, 422)
    if not available_to(curator):
        raise Refusal("VOICE_UNAVAILABLE", _KEPT, 503)
    voice = AuthorizedVoiceProvider(
        database, ProviderCoordinates("", session, recording),
        authorization=CorpusImportAuthorization(database),
    )
    try:
        spoken = voice.convert(
            owner_key=curator, voice_id=Config.ELEVENLABS_TRAINING_VOICE_ID,
            audio=b64decode(guide), filename="guide.wav", content_type="audio/wav",
        )
    except ProcessingAuthorizationError as error:
        raise Refusal(error.code, error.message, error.status) from error
    except VoiceProviderError as error:
        raise Refusal(error.code or error.kind, error.message or _KEPT, error.status or 502) from error

    signal = decode_audio_to_pcm(spoken.audio)
    if signal is None or not len(signal):
        raise Refusal("VOICE_UNAVAILABLE", _KEPT, 502)
    return _wav(signal)

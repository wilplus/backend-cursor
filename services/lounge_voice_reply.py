"""Private audio and delivery analysis for a sent chat recording."""
import logging
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

logger = logging.getLogger(__name__)

from services.chats import _bytes
from services.refusal import Refusal
from utils.ids import is_uuid

TABLE = "lounge_voice_replies"
MAX_BYTES = 4 * 1024 * 1024
MIMES = {"audio/webm", "audio/mp4", "audio/ogg", "audio/wav"}
SETUP_MIMES = MIMES | {"audio/mpeg", "audio/x-m4a", "audio/aac", "audio/flac", "audio/x-wav"}
SETUP_UPLOAD_BYTES = 12 * 1024 * 1024
SETUP_UPLOAD_SECONDS = 900


def _message(database, user: str, turn: str, *, by_message_id: bool = False) -> dict:
    row = None
    if is_uuid(turn):
        read = database.get_lounge_message_by_id if by_message_id else database.get_lounge_message_by_client_id
        row = read(user, turn)
    if (not row or row.get("chat_erased") or row.get("role") != "user"
            or (row.get("metadata") or {}).get("voice_clip") is not True):
        raise Refusal("NOT_FOUND", "Recording not found.", 404)
    return row


def _attachment(database, key: str, fields: str) -> dict | None:
    rows = (database.client.table(TABLE).select(fields).eq("message_id", key)
            .limit(1).execute().data or [])
    return rows[0] if rows else None


def _scope(row: dict, user: str, turn: str) -> dict:
    from services.chat_practice import REPLY_ID

    meta = row.get("metadata") or {}
    focus = meta.get("review_focus")
    return {
        "user": user, "turn": turn, "project": meta.get("arc_id"),
        "take": meta.get("take_session_id"), "snippet": focus.get("snippet_id") if isinstance(focus, dict) else None,
        REPLY_ID: meta.get(REPLY_ID),
    }


def _is_warmup(database, user: str, row: dict) -> bool:
    from services.own_chats import owned
    from services.vv_baseline import recording_locked

    meta = row.get("metadata") or {}
    if (meta.get("place") != "speaking"
            or any(meta.get(key) for key in ("arc_id", "take_session_id", "chat", "chat_practice_reply_id"))):
        return False
    chat_id = meta.get("chat_id")
    if chat_id:
        # The main Speaking Coach has an own-chat ID. Other own chats can
        # share the speaking place without being part of first-Take setup.
        chat = owned(database, user, chat_id) if is_uuid(chat_id) else None
        if not chat or chat.get("legacy_place") != "speaking" or chat.get("arc_id"):
            return False
    return recording_locked(database, user)


def _collect_later(database, user: str, audio: bytes, payload: dict) -> None:
    from services.baseline_clips import absorb_later

    try:
        absorb_later(database, user, audio, str(payload.get("transcript") or ""),
                     str(payload.get("language") or "pl"), float(payload.get("duration_ms") or 0) / 1000.0)
    except Exception:
        logger.warning("vv baseline: later answer was not folded", exc_info=True)


def save(database, user: str, turn: str, raw: bytes, content_type: str, receipt: str) -> dict:
    from services.chat_voice_attempt import analyze, has_speech_timing, receipt_payload

    if not raw or len(raw) > MAX_BYTES or content_type not in MIMES:
        raise Refusal("INVALID_AUDIO", "This recording could not be attached.", 422)
    row = _message(database, user, turn)
    digest = sha256(raw).hexdigest()
    existing = _attachment(database, row["id"], "sha256")
    if existing:
        if existing["sha256"] != digest:
            raise Refusal("RECORDING_CHANGED", "A different recording is already attached.", 409)
        return {"attached": True}
    payload = receipt_payload(receipt)
    if (not payload or payload.get("audio_hash") != digest
            or any(payload.get(key) != value for key, value in _scope(row, user, turn).items())):
        raise Refusal("VOICE_RECEIPT_INVALID", "This recording could not be verified.", 422)
    warmup = _is_warmup(database, user, row)
    if warmup and not has_speech_timing(payload):
        raise Refusal("NO_WORDS", "No words heard.", 422)
    analysis = analyze(database, user, raw, payload, warmup=warmup)
    if warmup:
        from services.vv_baseline import warmup_evidence

        evidence = warmup_evidence(analysis)
        if evidence:
            analysis["warmup"] = evidence
            analysis["setup_sample"] = {"turn": turn, "message_id": row["id"]}
    created = (database.client.table(TABLE).upsert({
        "message_id": row["id"], "content_type": content_type,
        "audio": "\\x" + raw.hex(), "sha256": digest,
        "analysis": analysis,
    }, on_conflict="message_id", ignore_duplicates=True).execute().data or [])
    if created and not warmup:
        _collect_later(database, user, raw, payload)
    if not created:
        winner = _attachment(database, row["id"], "sha256")
        if not winner or winner.get("sha256") != digest:
            raise Refusal("RECORDING_CHANGED", "A different recording is already attached.", 409)
    return {"attached": True}


def save_setup_upload(database, adapter, user: str, raw: bytes, content_type: str,
                      filename: str, language: str) -> None:
    """An upload is a private source message. The normal attachment trigger
    counts its measured speech exactly once and reverses it on erasure.
    """
    from services.audio_metrics import SAMPLE_RATE, decode_audio_to_pcm
    from services.chat_voice_attempt import analyze, hear, receipt_payload
    from services.lounge_messages import thread_stamp
    from services.vv_baseline import recording_locked, save as save_baseline, upload_energy_references, warmup_evidence

    if not raw or len(raw) > SETUP_UPLOAD_BYTES or content_type not in SETUP_MIMES:
        raise Refusal("INVALID_AUDIO", "This recording could not be attached.", 422)
    if not recording_locked(database, user):
        return
    digest = sha256(raw).hexdigest()
    turn = str(uuid5(NAMESPACE_URL, f"voice-setup:{user}:{digest}"))
    if read_attempt(database, user, turn, (None,)):
        return
    decoded = decode_audio_to_pcm(raw, max_seconds=SETUP_UPLOAD_SECONDS + 1)
    if decoded is None:
        raise Refusal("INVALID_AUDIO", "This recording could not be attached.", 422)
    if len(decoded) > SETUP_UPLOAD_SECONDS * SAMPLE_RATE:
        raise Refusal("TOO_LONG", "Choose a shorter recording.", 413)
    if not save_baseline(database, user, {"setup_attempted": True}):
        raise Refusal("SETUP_NOT_SAVED", "Could not save voice setup.", 503)
    heard = hear(adapter, raw, user=user, filename=filename, duration=None, turn=turn, warmup=True)
    payload = receipt_payload(heard.get("voice_receipt"))
    if payload is None:
        raise Refusal("VOICE_RECEIPT_INVALID", "This recording could not be verified.", 422)
    analysis = analyze(database, user, raw, payload, warmup=True)
    evidence = warmup_evidence(analysis, max_seconds=SETUP_UPLOAD_SECONDS)
    if not evidence:
        raise Refusal("NO_BASELINE_SPEECH", "I couldn’t use that recording.", 422)
    analysis["warmup"] = evidence
    analysis["setup_refs"] = upload_energy_references(raw, analysis, turn)
    result = database.client.rpc("save_vv_setup_upload_v1", {
        "p_owner": user, "p_turn": turn, "p_body": "Wgrane nagranie" if language == "pl" else "Uploaded recording",
        "p_at": thread_stamp(database, user), "p_duration": heard.get("duration_ms"),
        "p_audio": "\\x" + raw.hex(), "p_type": content_type, "p_digest": digest, "p_analysis": analysis,
    }).execute()
    if result.data is not True:
        raise Refusal("VOICE_ATTACHMENT_FAILED", "Could not save the recording.", 503)


def read_analysis(database, user: str, turn: str, project: str | None) -> dict | None:
    """Recheck ownership and chat scope before reading saved delivery evidence."""
    attempt = read_attempt(database, user, turn, (project,))
    return attempt[1] if attempt else None


def read_attempt(database, user: str, turn: str, projects: tuple[str | None, ...],
                 *, by_message_id: bool = False) -> tuple[dict, dict] | None:
    """Return the evidence and immutable message that owns it."""
    try:
        row = _message(database, user, turn, by_message_id=by_message_id)
    except Refusal:
        return None
    meta = row.get("metadata") or {}
    project = meta.get("arc_id")
    if project not in projects or (not project and (meta.get("place") != "speaking" or meta.get("chat"))):
        return None
    analysis = (_attachment(database, row["id"], "analysis") or {}).get("analysis")
    return (row, analysis) if isinstance(analysis, dict) else None


def read(database, user: str, turn: str) -> tuple[bytes, str]:
    row = _message(database, user, turn)
    clip = _attachment(database, row["id"], "audio,content_type")
    audio = _bytes(clip.get("audio")) if clip else b""
    if not clip or not audio:
        raise Refusal("NOT_FOUND", "Recording not found.", 404)
    return audio, clip["content_type"]

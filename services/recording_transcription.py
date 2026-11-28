"""The transcription stage of the recording pipeline.

This module owns exactly the behavior that turns an accepted recording into a
punctuated word-timestamp stream.  It deliberately does not cut pieces, align
slides, compute acoustics, rank feedback, or persist snippets.

Failure semantics match the former inline implementation: provider and text
normalization failures are logged and return an empty/degraded transcript.  The
canonical-piece stage remains responsible for turning missing word timestamps
into the explicit retryable processing failure.
"""
from __future__ import annotations

from dataclasses import replace
import logging
from typing import Any, Optional

from services.recording_state import RecordingState


logger = logging.getLogger(__name__)


# OpenAI Whisper rejects uploads larger than 25MB; compress above this
# threshold (a touch under 25MB for multipart/header headroom).
WHISPER_MAX_BYTES = 24 * 1024 * 1024


def merge_slide_vocabulary(session_context: Optional[dict]) -> Optional[list[str]]:
    """Merge domain vocabulary and slide titles for Whisper priming."""
    context = session_context or {}
    terms = list(context.get("domain_vocabulary") or [])
    for slide in (context.get("slides") or []):
        if isinstance(slide, dict):
            title = (slide.get("title") or "").strip()
            if title:
                terms.append(title)

    seen: set[str] = set()
    merged: list[str] = []
    for term in terms:
        key = (term or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(term.strip())
        if len(merged) >= 120:
            break
    return merged or None


def _transcription_audio(
    state: RecordingState,
    *,
    log: logging.Logger,
) -> tuple[bytes, str]:
    """Return Whisper-safe bytes/name, preserving original bytes on failure."""
    whisper_bytes = state.audio_bytes
    whisper_name = state.filename or "lab.webm"
    if len(state.audio_bytes) <= WHISPER_MAX_BYTES:
        return whisper_bytes, whisper_name

    from services.audio_metrics import compress_audio_for_whisper

    compressed = compress_audio_for_whisper(state.audio_bytes)
    if compressed and len(compressed) < len(state.audio_bytes):
        log.info(
            "process_lab_recording: compressed audio for whisper "
            "sid=%s %d→%d bytes",
            state.session_id,
            len(state.audio_bytes),
            len(compressed),
        )
        return compressed, "lab.mp3"
    return whisper_bytes, whisper_name


def _language_hint(session_context: Optional[dict]) -> Optional[str]:
    if not isinstance(session_context, dict):
        return None
    # ``language`` is a UI/intake locale in older payloads. It must never
    # steer the content language of a new recording. Only an explicit
    # recording/transcription hint is eligible here; otherwise Whisper
    # detects from the audio itself.
    language = session_context.get("transcription_language")
    return (str(language).strip() or None) if language else None


def _settle_transcription_charge(
    state: RecordingState,
    transcription: dict,
    *,
    log: logging.Logger,
) -> None:
    """Settle the idempotent post-transcription token charge, best-effort."""
    try:
        from services.token_account import charge
        from services.token_prices import band_for_seconds

        activity = (
            "reread"
            if (state.recording_kind or "spoken") == "read"
            else band_for_seconds(transcription.get("duration"))
        )
        charge(
            str(state.user_id),
            activity,
            ref_id=str(state.recording_id),
        )
    except Exception as error:
        log.warning(
            "lab: token charge failed sid=%s err=%s",
            state.session_id,
            error,
        )


def _normalize_words(
    words: list,
    segments: list,
    *,
    session_id: str,
    log: logging.Logger,
) -> list:
    """Restore deterministic punctuation/run-on boundaries, best-effort."""
    normalized = words
    if normalized and segments:
        try:
            from services.slide_word_split import restore_punctuation

            normalized = restore_punctuation(normalized, segments)
        except Exception as error:
            log.warning(
                "process_lab_recording: punctuation restore failed sid=%s: "
                "%s (raw words kept)",
                session_id,
                error,
            )

    if normalized:
        try:
            from services.slide_word_split import (
                runon_split_enabled,
                split_runon_sentences,
            )

            if runon_split_enabled():
                normalized = split_runon_sentences(normalized)
        except Exception as error:
            log.warning(
                "process_lab_recording: run-on sentence split failed "
                "sid=%s: %s (words kept as-is)",
                session_id,
                error,
            )
    return normalized


def recording_provider_adapter(
    database: Any,
    authorization: Any,
    *,
    session_id: str,
    recording_id: Optional[str],
    user_id: Optional[str],
) -> Any:
    """The ONE authorized provider adapter for a recording's provider calls.

    Built exactly as the live transcription stage builds it, and shared with
    the founder's measurement script (scripts/measure_transcripts.py, D-ML-1)
    so a measurement can never reach the provider by a second path. With the
    Phase-1 gate enforced, a training-corpus import runs under the founder's
    corpus basis (N58, 0435) and anything else under the recording owner's
    resolved acquisition principal; an owner that cannot be resolved is a
    terminal refusal. With the gate off, the adapter carries the inactive
    marker the pipeline has always carried.
    """
    from services.authorized_provider import (
        AuthorizedProviderAdapter,
        ProviderCoordinates,
        corpus_import_adapter,
    )

    if authorization.enforced:
        session = database.v2_get_session_by_id(session_id) or {}
        # A training-corpus import: the founder's corpus basis (N58,
        # 0435), never a principal.
        adapter = corpus_import_adapter(
            database, session, take_id=session_id,
            recording_id=recording_id)
        if adapter is not None:
            return adapter
        principal_id = authorization.resolve_acquisition_principal(
            str(session.get("owner_principal_id") or ""),
            user_id=user_id,
            recording_id=recording_id,
        )
        if not principal_id:
            from services.processing_authorization import ProcessingAuthorizationError
            raise ProcessingAuthorizationError(
                "PROCESSING_PRINCIPAL_UNRESOLVED",
                "The recording owner could not be resolved.", 403,
            )
    else:
        principal_id = "phase1-gate-inactive"
    return AuthorizedProviderAdapter(
        database,
        ProviderCoordinates(
            acquisition_principal_id=principal_id,
            take_id=session_id,
            recording_id=recording_id,
        ),
        authorization=authorization,
    )


def parallel_transcription_enabled() -> bool:
    """The setting for a Take transcribed in parts at once (N418)."""
    try:
        from config import Config
        return bool(Config.PARALLEL_TRANSCRIPTION_ENABLED)
    except Exception:  # noqa: BLE001 -- a broken setting means the one call
        return False


def transcribe_take_audio(
    adapter: Any,
    audio_bytes: bytes,
    whisper_bytes: bytes,
    whisper_name: str,
    *,
    vocabulary: Optional[list],
    language: Optional[str],
    usage_surface: str,
    usage_user_id: Optional[str],
    usage_session_id: str,
    parallel: Optional[bool] = None,
    log: logging.Logger = logger,
) -> Optional[dict]:
    """A Take's transcription: in parts at once when the setting is on and
    the Take is long enough (N418), else, and whenever the parts fail, the
    one whole-file call it always was. ``parallel`` overrides the setting
    (the measurement script compares both)."""
    use_parts = parallel_transcription_enabled() if parallel is None else parallel
    log.info("transcription path=%s", "parts" if use_parts else "one_call")
    if use_parts:
        from services.processing_authorization import ProcessingAuthorizationError
        from services.parallel_transcription import transcribe_in_parts
        try:
            parts = transcribe_in_parts(
                adapter, audio_bytes, vocabulary=vocabulary, language=language,
                usage_surface=usage_surface, usage_user_id=usage_user_id,
                usage_session_id=usage_session_id)
        except ProcessingAuthorizationError:
            raise
        except Exception as error:  # noqa: BLE001 -- the one call takes over
            log.warning("parallel transcription failed, one call instead: %s", error)
            parts = None
        if parts is not None:
            return parts
    return adapter.transcribe_audio(
        whisper_bytes,
        whisper_name,
        vocabulary=vocabulary,
        language=language,
        usage_surface=usage_surface,
        usage_user_id=usage_user_id,
        usage_session_id=usage_session_id,
    )


def transcribe_recording(
    state: RecordingState,
    *,
    log: logging.Logger = logger,
) -> RecordingState:
    """Return a new state containing the normalized Whisper transcript."""
    try:
        from services.db import db
        from services.processing_authorization import ProcessingAuthorizationService

        authorization = ProcessingAuthorizationService(db)
        whisper_bytes, whisper_name = _transcription_audio(state, log=log)
        adapter = recording_provider_adapter(
            db, authorization,
            session_id=state.session_id,
            recording_id=state.recording_id,
            user_id=str(state.user_id) if state.user_id else None,
        )
        once = bool((state.session_context or {}).get("one_transcription"))
        transcription = transcribe_take_audio(
            adapter,
            state.audio_bytes,
            whisper_bytes,
            whisper_name,
            vocabulary=merge_slide_vocabulary(state.session_context),
            language=_language_hint(state.session_context),
            usage_surface=f"whisper_{state.recording_kind or 'spoken'}",
            usage_user_id=state.user_id,
            usage_session_id=state.session_id,
            parallel=False if once else None,
            log=log,
        )
        if transcription is None:
            return replace(state, segments=(), words_all=())
        transcription = transcription or {}
        segments = list(transcription.get("segments") or [])
        words = list(transcription.get("words") or [])
        # Persist the provider's explicit language result. Without this, a
        # successfully transcribed live Take later reaches the blind-review
        # router as ``language_unknown``. This never infers from transcript
        # text and never overwrites previously frozen language evidence.
        from services.rater_languages import normalize_provider_language
        detected_language = normalize_provider_language(
            transcription.get("language")
        )
        stored_language = None
        try:
            persisted = db.get_recording_languages([state.recording_id])
            row = persisted.get(str(state.recording_id)) if isinstance(persisted, dict) else None
            stored_language = normalize_provider_language(
                row.get("transcription_language") if isinstance(row, dict) else row
            )
        except Exception as error:  # noqa: BLE001 -- provider result remains authoritative
            log.info("recording language lookup unavailable sid=%s: %s", state.session_id, error)
        if detected_language:
            persisted_language = db.set_recording_transcription_language_if_missing(
                state.recording_id,
                detected_language,
            )
            stored_language = normalize_provider_language(persisted_language) or stored_language
            if stored_language != detected_language:
                log.warning(
                    "recording language was not persisted or conflicts "
                    "sid=%s recording_id=%s detected=%s stored=%s",
                    state.session_id,
                    state.recording_id,
                    detected_language,
                    stored_language,
                )
        content_language = stored_language or detected_language
        _settle_transcription_charge(state, transcription, log=log)
    except Exception as error:
        from services.processing_authorization import ProcessingAuthorizationError
        if isinstance(error, ProcessingAuthorizationError):
            # Authority failures are terminal domain errors. They must never
            # masquerade as an empty transcript or a successful degraded run.
            raise
        log.warning(
            "process_lab_recording.voice_metrics_diag sid=%s "
            "status=transcription_failed err=%s (acoustics still computed)",
            state.session_id,
            error,
        )
        return replace(state, segments=(), words_all=())

    words = _normalize_words(
        words,
        segments,
        session_id=state.session_id,
        log=log,
    )
    return replace(
        state,
        segments=tuple(segments),
        words_all=tuple(words),
        transcription_language=content_language,
    )

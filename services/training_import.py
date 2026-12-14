"""Training-audio import (founder 2026-07-28) — bulk audio in, coach-reviewable
pieces out, WITHOUT minting a project the speaker owns.

THE ASK. "Can I upload numerous audio files and have them only chopped into
pieces for the coach — a tick that says this is training data, not a new
project?" This is that lane.

WHAT IT DOES. Each file runs the SAME pipeline a live take runs — transcribe,
cut ≤200-char pieces, neutral acoustic metrics, stars, the coach packet. Nothing
about the analysis is special-cased: an imported take and a recorded take are
indistinguishable downstream, which is the point (the corpus must match what
the model will see in production).

WHAT IT DOESN'T DO — the "tick", implemented as TWO markers:

  1. ``v2_sessions.source = 'training_import'`` (not 'audit_upload'). This one
     line is the whole isolation, because every user-facing and baseline query
     in the codebase filters ``source='audit_upload'``:
       * the user's history / project list        → import never appears
       * v2_list_user_lab_sessions                → THE baseline reader behind
         voice_confidence and delivery_stars
       * the coach's live review queue            → untouched (LIVE LOOP)
     That baseline exclusion is not a nicety. Those baselines are
     SPEAKER-RELATIVE: importing fifty other people's talks under one user id
     would blend fifty voices into that user's "own norm" and quietly corrupt
     every read they get afterwards. Imports still z-score against THEMSELVES
     (the within-take path, ≥6 pieces), which is the honest reference for a
     one-off talk.

  2. ``recordings.recording_origin = 'admin_import'`` + ``source_metadata``
     (speaker label, source note, filename, importer) — the provenance the
     migration comment always anticipated but nothing ever wrote.

WHY IT STILL GETS AN ARC. The founder asked for "no project", but every coach
surface — the star review, the ideal text, breakthroughs, review-state — is
ARC-scoped, and ``get_arc_sessions`` does NOT filter source. So an import with
no arc would be analysed and then invisible to the coach, which defeats the
purpose. Each import therefore gets its own single-take arc: the coach sees a
normal review surface with zero new endpoints, and the speaker still never
sees a project, because the project LIST is source-filtered. "Not a project"
turns out to mean "an arc that isn't yours to see", not "no arc".

SWITCHED ON, PROPERLY (founder 2026-10-06, panel answer CO1 A, decisions
log N56.4; its code switch removed 2026-10-12, "remove the learning
doors"), for coaches and admins only, for audio the founder holds the
rights to, with the language required:

  * each import runs the same confident-moment spotting as a Take, V3's
    blocks of about 75 words and the machine's pick per block
    (services/corpus_spotting.py), stored on the session and never shown;
  * its label queue holds each block's pick and one rival from the same
    block, then the mixed queue over the rest
    (confidence_labels.corpus_label_queue);
  * its speaker (the "Whose voice this is" field; no name = a speaker of
    its own) gets one fixed 80/20 learn/test split, stored once and never
    re-shuffled (services/corpus_split.py, migration 0433).

What may leave for training is not decided here. The learning doors'
switches were removed 2026-10-12 ("remove the learning doors"); each door
names the surfaces it releases in config.py, and an import's blind labels
are labels like any other (docs/LEARNING-AND-QUORUM.md).

PROVIDER CALLS. The transcription runs inside ``process_lab_recording``, the
one wrapper that puts every provider call of a recording through the
canonical authorization/permit path when
``PLF1_PROCESSING_AUTHORIZATION_MODE=enforce``. The spotting and the split
call no provider.

FENCES. AC-9 — nothing here surfaces a score; imports are not user-facing at
all. BLIND COACH — imports flow to the SAME blind labeling surface as real
takes and carry no machine verdict. LIVE LOOP — a separate source value and
its own endpoints; the live record path is untouched. NOT SYNTHETIC — this is
real human speech, so it does NOT trip the Subsystem-S wall in
learning_export (``data_origin='synthetic'``); imports are legitimate
coach-truth training material.
"""
from __future__ import annotations

import logging
import os
import uuid
from typing import Any, Optional

logger = logging.getLogger(__name__)

# The session-source marker. Anything NOT 'audit_upload' is invisible to the
# user's history and to the per-speaker baseline readers — that is the entire
# isolation mechanism, so this constant is load-bearing.
IMPORT_SOURCE = "training_import"

# The recordings-row provenance marker (the value add_admin_import_fields_to_
# recordings.sql named in its own comment and nothing ever wrote).
IMPORT_ORIGIN = "admin_import"

# ── The ticks (founder 2026-07-28) ────────────────────────────────────────
# COACH-ONLY. A normal user's upload always runs everything — they are not
# offered a choice, because a half-analysed take is a broken deliverable. The
# coach building a training corpus has the opposite need: fifty files, only
# the confidence signal wanted, and the LLM layers are the whole cost.
#
#   confidence  (always on, not really a tick) transcript → pieces → acoustics
#               → acoustic read → voice-confidence → the mixed blind-label
#               queue. This IS the corpus. Whisper is the only spend.
#   analytics   the per-piece LLM layers — topic stickiness, say-it-stronger,
#               the suggestion stars. Feeds the ADVICE model (Model 2), not
#               the confidence model. ~16 model calls per file.
#   ideal_text  best-per-slide assembly + the continuity polish. A user
#               deliverable; irrelevant to any corpus.
STAGE_CONFIDENCE = "confidence"
STAGE_ANALYTICS = "analytics"
STAGE_IDEAL_TEXT = "ideal_text"
ALL_STAGES = (STAGE_CONFIDENCE, STAGE_ANALYTICS, STAGE_IDEAL_TEXT)
DEFAULT_STAGES = (STAGE_CONFIDENCE,)


def normalize_stages(raw: Any) -> set:
    """Parse the requested stages → a set that always contains 'confidence'.

    Accepts a list, a comma-separated string, or None (→ the default).
    Unknown names are dropped rather than erroring: a newer FE sending a
    stage this build doesn't have should degrade to the stages it does,
    not fail the upload. 'confidence' is forced on because without the
    transcript and acoustics there is no take at all — un-ticking it would
    mean "store the file and do nothing", which is what a bucket is for."""
    if raw is None:
        return set(DEFAULT_STAGES)
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",")]
    elif isinstance(raw, (list, tuple, set)):
        parts = [str(p).strip() for p in raw]
    else:
        return set(DEFAULT_STAGES)
    picked = {p for p in parts if p in ALL_STAGES}
    picked.add(STAGE_CONFIDENCE)
    return picked


_AUDIO_EXTS = (".webm", ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".mp4",
               ".aac", ".oga", ".opus")

_CONTENT_TYPES = {
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".mp4": "audio/mp4",
    ".wav": "audio/wav", ".ogg": "audio/ogg", ".oga": "audio/ogg",
    ".opus": "audio/ogg", ".flac": "audio/flac", ".aac": "audio/aac",
    ".webm": "audio/webm",
}


def is_audio_filename(name: Any) -> bool:
    """Extension-based audio check for the CLI's folder walk. Pure."""
    if not isinstance(name, str) or not name.strip():
        return False
    return os.path.splitext(name)[1].lower() in _AUDIO_EXTS


def content_type_for(name: Any) -> str:
    """Best-guess content type from the filename; ffmpeg sniffs the real
    container anyway, so this only labels the stored object. Pure."""
    ext = os.path.splitext(name)[1].lower() if isinstance(name, str) else ""
    return _CONTENT_TYPES.get(ext, "audio/webm")


def build_source_metadata(*, filename: Any, speaker_label: Any = None,
                          source_note: Any = None, imported_by: Any = None,
                          imported_at: Any = None) -> dict:
    """The ``recordings.source_metadata`` blob — provenance for a corpus row.

    ``speaker_label`` is the one field worth insisting on for a multi-speaker
    corpus: without it, nothing downstream can tell whose voice a piece is,
    and a per-speaker model has no grouping key. Pure; drops empties."""
    out: dict = {"source_kind": "training_import"}
    for key, value in (("source_title", filename),
                       ("speaker_label", speaker_label),
                       ("import_notes", source_note),
                       ("imported_by", imported_by),
                       ("imported_at", imported_at)):
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    return out


def import_training_audio(
    *,
    audio_bytes: bytes,
    filename: str,
    user_id: Optional[str],
    topic: str,
    speaker_label: Optional[str] = None,
    source_note: Optional[str] = None,
    content_type: Optional[str] = None,
    database=None,
    run_gate: bool = True,
    stages: Any = None,
    queue_per_band: int = 5,
    idempotency_key: Optional[str] = None,
    language: Optional[str] = None,
) -> dict:
    """Import ONE audio file as a coach-reviewable training take.

    Returns ``{ok, session_id, arc_id, recording_id, snippet_count}`` on
    success, or ``{ok: False, reason, detail}`` when the min-content gate
    rejects the audio (silence / corrupt / too short) or a step fails. Never
    raises — a bad file in a batch must not abort the batch.

    ``run_gate`` keeps the same min-content gate the live upload runs, so junk
    never enters the corpus; a caller who has already gated can skip it.
    """
    if database is None:
        from services.db import db as database


    prepared = prepare_training_import(
        audio_bytes=audio_bytes, filename=filename, user_id=user_id,
        topic=topic, speaker_label=speaker_label, source_note=source_note,
        content_type=content_type, database=database, run_gate=run_gate,
        stages=stages, idempotency_key=idempotency_key, language=language,
    )
    if not prepared.get("ok") or prepared.get("duplicate"):
        return prepared
    return run_training_import_analysis(
        prepared=prepared, audio_bytes=audio_bytes, filename=filename,
        database=database, queue_per_band=queue_per_band,
    )


def _acted_fields(acted: Optional[dict]) -> dict:
    """The founder's own acted mistake (N708): its state and their name for
    it, kept on the import. An acted import never enters a coach's queue
    (training_import_setup.setup_complete)."""
    if not acted:
        return {}
    return {"acted": dict(acted)}


def stamp_spoken_language(context: dict, language: str) -> None:
    """The spoken language, and one transcription call. Parts plus a second
    whole-file call was the multi-minute wait on a longer take."""
    code = str(language).strip().lower()
    context["language"] = code
    context["transcription_language"] = code
    context["one_transcription"] = True


def _refusal(language: Optional[str]) -> Optional[dict]:
    """Why an import may not start, or None: no language was given (N56.4:
    the language is required)."""
    if not (isinstance(language, str) and language.strip()):
        return {"ok": False, "reason": "no_language",
                "detail": "language is required (ISO-639-1, e.g. pl)"}
    return None


def _duplicate_import(database, idem: str, picked_stages: set,
                      filename: str) -> Optional[dict]:
    """The import this idempotency key already produced, or None."""
    if not idem:
        return None
    try:
        existing = database.takes.find_training_import_by_key(idem)
        if existing:
            ctx = existing.get("intake_context") or {}
            from services.confidence_labels import stored_selection_records
            return {
                "ok": True, "duplicate": True,
                "session_id": existing.get("id"),
                "arc_id": existing.get("arc_id"),
                "stages": sorted(picked_stages),
                "queue_count": len(stored_selection_records(ctx)),
                "filename": filename,
            }
    except Exception as e:
        # A failed lookup must not block the import; the worst case is
        # the duplicate this key existed to prevent, which is strictly
        # better than refusing a legitimate first import.
        logger.warning("training_import: idempotency lookup failed: %s", e)
    return None


def _create_import_session(database, session_id, arc_id, user_id, topic, speaker_label,
                           language, acted, duration_sec, idem, admin_speaker, upload_sha256):
    """Write the session and its provenance before linking any recording."""
    session_context: dict = {"topic": topic}
    if admin_speaker:
        session_context.update(admin_speaker=admin_speaker, upload_sha256=upload_sha256)
    if speaker_label:
        session_context["speaker_label"] = str(speaker_label).strip()
    if idem:
        session_context["import_key"] = idem
    if language and str(language).strip():
        stamp_spoken_language(session_context, language)
    session_context.update(_acted_fields(acted))
    # Parked so the STATUS poll can report it without re-reading the audio —
    # duration is what separates "never decoded" from "decoded but nothing
    # transcribed" on a zero-piece import (FE §6).
    if duration_sec:
        session_context["duration_sec"] = round(duration_sec, 1)
    try:
        database.takes.v2_create_internal_session(session_id)
        kept = database.takes.set_session_intake_context(session_id, session_context)
        if admin_speaker and not kept:
            raise RuntimeError("Could not save speaker")
        # THE MARKER IS NOT OPTIONAL — fail loudly if it doesn't land.
        #
        # This silently returned False for every import until 2026-07-29:
        # v2_sessions.source carries an enum CHECK that didn't list
        # 'training_import', so the UPDATE 23514'd, the best-effort setter
        # swallowed it, and nobody checked. The import then "succeeded" —
        # pieces cut, queue built — while the session kept source='interview'
        # and was invisible to the corpus index forever. The coach could not
        # reach their own import after a reload.
        #
        # An unmarked import is not a lesser import, it is a LOST one: the
        # marker is simultaneously the index key and the isolation that keeps
        # a many-voice corpus out of one speaker's baseline. Better to refuse
        # the import and name the migration than to write an orphan.
        if not database.takes.set_session_source(session_id, IMPORT_SOURCE):
            logger.error(
                "training_import: could not mark session %s as %s — "
                "refusing the import rather than orphaning it",
                session_id, IMPORT_SOURCE,
            )
            return None, {
                "ok": False, "reason": "source_marker_failed",
                "detail": "could not mark the session as a training import "
                          "(run migrations/add_training_import_source.sql)",
                "session_id": session_id,
            }
        if user_id:
            attributed = database.takes.set_session_user_id(session_id, str(user_id))
            if admin_speaker and not attributed:
                raise RuntimeError("Could not save uploader")
        database.takes.set_session_arc(session_id, arc_id, 1)
        # The job state the FE polls (reuses the async-analysis lane the live
        # path already has: processing → ready | failed).
        try:
            database.takes.set_session_analysis_state(session_id, "processing")
        except Exception:
            pass
        try:
            database.takes.set_session_presentation_duration(session_id, duration_sec)
        except Exception:
            pass   # duration is metadata, never a reason to lose the import
    except Exception as e:
        logger.error("training_import: session setup failed for %s: %s",
                     session_id, e)
        return None, {"ok": False, "reason": "session_failed", "detail": str(e)}

    return session_context, None


def prepare_training_import(
    *,
    audio_bytes: bytes,
    filename: str,
    user_id: Optional[str],
    topic: str,
    speaker_label: Optional[str] = None,
    source_note: Optional[str] = None,
    content_type: Optional[str] = None,
    database=None,
    run_gate: bool = True,
    stages: Any = None,
    idempotency_key: Optional[str] = None,
    language: Optional[str] = None,
    acted: Optional[dict] = None,
    admin_session: Optional[str] = None,
    admin_speaker: Optional[dict] = None,
    upload_sha256: Optional[str] = None,
) -> dict:
    """Everything BEFORE the expensive analysis: gate, store the audio, write
    the session + recording rows, mark the session 'processing'.

    ``language`` — ISO-639-1 ('pl', 'de', …). None = auto-detect. It rides
    session_context to the transcriber; see the LANGUAGE note in
    services/openai_service.transcribe_audio for why a non-English import
    needs it (our Whisper prompt is English and biases detection).

    Split out so the HTTP route can return 202 in a second or two and run the
    analysis in a background thread (founder/FE 2026-07-28): the import is
    minutes of Whisper on a long talk, and the FE's proxy caps well below
    that. A gateway timeout on a request whose BE work then SUCCEEDS is the
    dangerous shape — the coach sees "failed", re-imports, and the corpus
    silently holds the same talk twice, labelled twice, trained on twice.

    ``idempotency_key`` closes the same hole from the other side: a retry
    carrying the key it already used returns the ORIGINAL import instead of
    creating a second one (``{"ok": True, "duplicate": True, ...}``).

    Returns the prepared context for run_training_import_analysis, or an
    ``{"ok": False, "reason": ...}`` the caller can surface. Never raises.

    Open since 2026-10-06 (founder, CO1 A, N56.4). An import creates corpus
    rows only: no dataset release, no training."""
    refused = _refusal(language)
    if refused is not None:
        return refused
    if database is None:
        from services.db import db as database

    from services.coach_video_storage import (
        coach_media_public_url, put_coach_object_bytes,
    )

    picked_stages = normalize_stages(stages)
    topic = (topic or "").strip()
    if not topic:
        return {"ok": False, "reason": "no_topic",
                "detail": "topic is required (it labels the take for review)"}
    if not audio_bytes:
        return {"ok": False, "reason": "no_audio", "detail": "empty file"}

    # Idempotency FIRST — before the gate, the upload, and any row. A retry
    # after a proxy timeout must cost nothing and create nothing.
    idem = (str(idempotency_key).strip() if idempotency_key else "")
    duplicate = _duplicate_import(database, idem, picked_stages, filename)
    if duplicate is not None:
        return duplicate

    # 1. The same gate the live path runs — silence and corrupt containers are
    #    rejected identically, so the corpus can't fill with unusable rows.
    duration_sec = 0.0
    if run_gate:
        try:
            from services.min_content_gate import evaluate_min_content_bytes
            gate = evaluate_min_content_bytes(audio_bytes)
            if not gate.get("ok"):
                return {"ok": False, "reason": gate.get("reason") or "gate",
                        "detail": "min-content gate rejected the audio"}
            duration_sec = float(gate.get("duration_sec") or 0)
        except Exception as e:
            logger.warning("training_import: gate failed for %s: %s",
                           filename, e)
            return {"ok": False, "reason": "gate_error", "detail": str(e)}

    session_id = admin_session or str(uuid.uuid4())
    recording_id = str(uuid.uuid4())
    # Its own single-take arc — see the module docstring on why imports get an
    # arc at all (every coach surface is arc-scoped).
    arc_id = str(uuid.uuid4())

    # 2. Store the parent audio (same bucket + key shape as a live take, so
    #    playback/offsets behave identically on the coach surfaces).
    ext = os.path.splitext(filename or "")[1].lower() or ".webm"
    parent_key = f"willab_lab/{session_id}/import_{uuid.uuid4().hex}{ext}"
    try:
        # The resolved bucket, not the literal (#484: the caller's bucket
        # is authoritative, so the literal could name a missing bucket).
        from services.coach_video_storage import default_media_bucket
        bucket = default_media_bucket()
        put_coach_object_bytes(
            bucket, parent_key, audio_bytes,
            content_type or content_type_for(filename),
        )
        parent_url = (coach_media_public_url(parent_key)
                      or f"s3://{bucket}/{parent_key}")
    except Exception as e:
        logger.error("training_import: upload failed for %s: %s", filename, e)
        return {"ok": False, "reason": "upload_failed", "detail": str(e)}

    # 3. Session — marked training_import so it never reaches the speaker's
    #    project list OR their acoustic baseline (the load-bearing line).
    session_context, error = _create_import_session(
        database, session_id, arc_id, user_id, topic, speaker_label,
        language, acted, duration_sec, idem, admin_speaker, upload_sha256)
    if error:
        return error

    # 4. Recording row with the provenance the schema always anticipated.
    from datetime import datetime, timezone
    rec_payload = {
        "id": recording_id,
        "user_id": str(user_id) if user_id else None,
        "session_v2_id": session_id,
        "storage_path": parent_key,
        "audio_url": parent_url,
        "duration": int(round(duration_sec)),
        "recording_origin": IMPORT_ORIGIN,
        "source_metadata": build_source_metadata(
            filename=filename, speaker_label=speaker_label,
            source_note=source_note, imported_by=str(user_id or ""),
            imported_at=datetime.now(timezone.utc).isoformat(),
        ),
    }
    try:
        database.recordings.create_recording(rec_payload)
    except Exception as ce:
        # Pre-migration envs lack recording_origin / source_metadata — the
        # import is still worth having, just without provenance columns.
        err_low = str(ce).lower()
        if ("recording_origin" in err_low or "source_metadata" in err_low
                or "pgrst204" in err_low):
            logger.warning(
                "training_import: provenance columns missing (run "
                "migrations/add_admin_import_fields_to_recordings.sql) — "
                "importing without them",
            )
            try:
                database.recordings.create_recording({
                    k: v for k, v in rec_payload.items()
                    if k not in ("recording_origin", "source_metadata")
                })
            except Exception as e2:
                return {"ok": False, "reason": "recording_failed",
                        "detail": str(e2)}
        else:
            logger.error("training_import: create_recording failed: %s", ce)
            return {"ok": False, "reason": "recording_failed", "detail": str(ce)}
    try:
        linked = database.takes.v2_set_session_recording(session_id, recording_id)
        if admin_speaker and not linked:
            raise RuntimeError("Could not link speaker to recording")
    except Exception as le:
        if admin_speaker:
            return {"ok": False, "reason": "recording_failed", "detail": str(le)}
        logger.warning("training_import: link recording failed: %s", le)

    return {
        "ok": True,
        "session_id": session_id,
        "arc_id": arc_id,
        "recording_id": recording_id,
        "parent_audio_url": parent_url,
        "session_context": session_context,
        "stages": sorted(picked_stages),
        "user_id": str(user_id) if user_id else None,
        "duration_sec": round(duration_sec, 1),
        "speaker_label": speaker_label or None,
        "language": session_context.get("language"),
        "filename": filename,
    }


def _spot(database, prepared: dict, filename: str) -> Optional[dict]:
    """The import's V3 spotting record, or None when it could not run. A
    failure costs the spotting only: the pieces are labellable either way
    and the queue falls back to the mixed policy."""
    try:
        from services.corpus_spotting import spot_import
        return spot_import(
            database, arc_id=prepared["arc_id"],
            session_id=prepared["session_id"],
            recording_id=prepared.get("recording_id"))
    except Exception as e:  # noqa: BLE001 - logged with the traceback
        logger.warning("training_import: V3 spotting failed for %s: %s",
                       filename, e, exc_info=True)
        return None


def _assign_split(database, session_context: dict, session_id: str) -> None:
    """Store this import's speaker split if the speaker has none yet."""
    try:
        from services.corpus_split import (
            assign_speaker_split, speaker_key_for,
        )
        assign_speaker_split(database, speaker_key_for(
            (session_context or {}).get("speaker_label"), session_id))
    except Exception as e:  # noqa: BLE001 - logged with the traceback
        logger.warning("training_import: split assignment failed sid=%s: %s",
                       session_id, e, exc_info=True)


def _store_queue(database, session_id: str, session_context: dict,
                 spotting: Optional[dict], queue_per_band: int,
                 filename: str) -> list:
    """Build the import's label queue and store it beside the spotting on
    the session; the queued snippet ids. Never raises: a failure leaves every
    piece labellable (the queue route then builds the cohort itself)."""
    try:
        from services.confidence_labels import (
            corpus_label_queue, selection_records,
        )
        from services.corpus_spotting import CONTEXT_KEY
        picked = corpus_label_queue(
            database.get_snippets_by_session(session_id) or [],
            spotting,
            target_size=max(0, int(queue_per_band)) * 3,
            seed=session_id,
        )
        records = selection_records(picked)
        stored: dict = {}
        if records:
            stored["label_queue_selection"] = records
        if spotting is not None:
            stored[CONTEXT_KEY] = spotting
        if stored:
            database.takes.set_session_intake_context(
                session_id, {**(session_context or {}), **stored})
        return [str(p.get("id")) for p in picked if p.get("id")]
    except Exception as e:  # noqa: BLE001 - logged with the traceback
        logger.warning("training_import: queue build failed for %s: %s "
                       "(non-fatal — every piece is still labellable)",
                       filename, e, exc_info=True)
        return []


def run_training_import_analysis(
    *, prepared: dict, audio_bytes: bytes, filename: str,
    database=None, queue_per_band: int = 5,
) -> dict:
    """The expensive half: analysis + the label queue. Safe to run in a
    background thread (it touches no request state) and stamps the session's
    analysis_state so the one-recording check has an answer either way.
    The words are marked ready as soon as the moments exist. Spotting and
    the VV suite follow, and neither holds that check."""
    if database is None:
        from services.db import db as database

    import time
    started = time.monotonic()

    def _timed(stage: str, begin: float) -> float:
        logger.info("training_import timing sid=%s stage=%s ms=%d",
                    session_id, stage, int((time.monotonic() - begin) * 1000))
        return time.monotonic()

    session_id = prepared["session_id"]
    arc_id = prepared["arc_id"]
    picked_stages = set(prepared.get("stages") or DEFAULT_STAGES)
    session_context = prepared.get("session_context") or {}
    user_id = prepared.get("user_id")

    # 5. The analysis — the SAME call a live take makes, with the unticked
    #    stages skipped (stages=None on the live path = everything, unchanged).
    stage = started
    try:
        from services.lab_recording import process_lab_recording
        readout = process_lab_recording(
            session_id=session_id,
            user_id=user_id,
            recording_id=prepared.get("recording_id"),
            audio_bytes=audio_bytes,
            filename=filename or "import.webm",
            session_context=session_context,
            parent_audio_url=prepared.get("parent_audio_url"),
            stages=picked_stages,
        ) or {}
        stage = _timed("transcribe_and_cut", stage)
    except Exception as e:
        logger.error("training_import: analysis failed for %s: %s",
                     filename, e, exc_info=True)
        try:
            database.takes.set_session_analysis_state(
                session_id, "failed", error=str(e)[:400])
        except Exception:
            pass
        return {"ok": False, "reason": "analysis_failed", "detail": str(e),
                "session_id": session_id, "arc_id": arc_id}

    # The words are marked ready before spotting, the label queue and the
    # VV suite. Those are the same recording measured or indexed again, and
    # none of them may hold the "writing out" screen.
    snippet_count = len(readout.get("snippets") or [])
    if snippet_count == 0:
        _had_text = bool((readout.get("transcript") or "").strip()) or bool(
            readout.get("segments"))
        _reason = "NO_CANDIDATES" if _had_text else "NO_SPEECH_DETECTED"
        _detail = (
            "the transcript was empty — if this audio is not in English, "
            "re-import it with a `language` code (e.g. pl)"
            if _reason == "NO_SPEECH_DETECTED" else
            "the audio transcribed but no piece cleared the cutter"
        )
        logger.warning(
            "training_import: ZERO pieces for %s reason=%s duration=%ss",
            filename, _reason, prepared.get("duration_sec"),
        )
        try:
            database.takes.set_session_analysis_state(
                session_id, "failed", error=f"{_reason}: {_detail}")
        except Exception:
            pass
        return {
            "ok": False, "reason": _reason, "detail": _detail,
            "session_id": session_id, "arc_id": arc_id,
            "snippet_count": 0, "queue_count": 0,
            "duration_sec": prepared.get("duration_sec"),
            "language": (session_context or {}).get("language"),
            "filename": filename,
        }

    try:
        database.takes.set_session_analysis_state(session_id, "ready")
        stage = _timed("ready", stage)
        from services import pitch_review
        pitch_review.schedule([session_id])
    except Exception:
        pass

    # 6. The V3 spotting (founder 2026-10-06, CO1 A, N56.4): the Take's own
    #    75-word blocks and the machine's pick per block, over this import's
    #    words. Stored on the session, never shown (BLIND COACH).
    spotting = _spot(database, prepared, filename)

    # 7. The label queue — each V3 block's pick and one rival from the same
    #    block, then the mixed boundary/balance/random selection over the
    #    rest. Persisted with auditable reason/probability metadata so the
    #    blind payload can remain clean while later evaluation can identify
    #    its random slice.
    queue_ids = _store_queue(database, session_id, session_context,
                             spotting, queue_per_band, filename)

    if STAGE_IDEAL_TEXT in picked_stages:
        try:
            from services.ideal_text_block import maybe_assemble_ideal_text
            # Pinned to THIS import's recording (founder 2026-10-05, N48.3
            # Q13 A): the pinned source is the deterministic transcript
            # document, never the legacy Best Presentation compose, which
            # this raw thread used to reach with no permit.
            maybe_assemble_ideal_text(arc_id, database=database,
                                      require_target=False,
                                      source_session_id=session_id)
        except Exception as e:
            logger.warning("training_import: ideal text failed for %s: %s",
                           filename, e)

    # 8. The speaker's learn/test split (N56.4): assigned once per speaker
    #    and never re-shuffled (services/corpus_split.py). Nothing trains on
    #    it; a failed write is assigned again by the speaker's next import.
    _assign_split(database, session_context, session_id)

    # The suite uses the upload already in memory. It runs after ready, so a
    # slow measure cannot put the writing-out screen back to waiting.
    try:
        from services.acted_examples import remember_suite
        remember_suite(database, session_id, session_context, audio=audio_bytes)
        _timed("vv_suite", stage)
    except Exception:
        logger.warning("training_import: acted suite was not measured for %s",
                       session_id, exc_info=True)
    _timed("total", started)

    return {
        "ok": True,
        "session_id": session_id,
        "arc_id": arc_id,
        "recording_id": prepared.get("recording_id"),
        "snippet_count": snippet_count,
        "queue_count": len(queue_ids),
        "stages": sorted(picked_stages),
        "duration_sec": prepared.get("duration_sec"),
        "speaker_label": prepared.get("speaker_label"),
        "filename": filename,
    }

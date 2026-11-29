"""Act it: the founder acts a mistake, then labels its fixes (N708).

The founder picks the state (for now only "tense": high arousal, negative
valence), names the mistake (one of their names, or a new one), and records
it. The recording goes through the corpus import lane unchanged
(``services.training_import``): the same content gate, the corpus
registration the processing-authorization path requires, the transcription
and the measurements. Its import carries ``intake_context.acted``
(``{"state", "pattern"}``), which keeps it out of every coach queue and the
Corpus list (``training_import_setup.setup_complete``). Its labels are
ordinary Pattern Library rows (source ``corpus``), so Sniper, Rephrase and
AI Audio shape them as they shape any clip.

The founder's own voice is kept, as every corpus import's audio is; nothing
here plays it to a speaker. Odyssey reads of these clips come later.
"""
from __future__ import annotations

import logging
from typing import Any

from services.refusal import Refusal

logger = logging.getLogger(__name__)

#: The states one can act. Only one for now (founder, N708).
STATES = ("tense",)
LANGUAGES = ("pl", "en")
SPEAKER_LABEL = "Act it"
#: About 12 seconds of speech: one sentence, one clip.
MAX_AUDIO_BYTES = 3_000_000
#: The founder's acted recordings read per list.
LIST_LIMIT = 200
#: An acted recording is the error, or the same line said correctly (N709).
ROLES = ("error", "correct")


def acted_of(session: Any) -> dict | None:
    """The acted marker of an import, or None."""
    ctx = session.get("intake_context") if isinstance(session, dict) else None
    acted = ctx.get("acted") if isinstance(ctx, dict) else None
    return acted if isinstance(acted, dict) else None


def _owned(session: Any, curator: str) -> bool:
    from services.corpus_coach_queue import is_corpus_import
    ctx = session.get("intake_context") if isinstance(session, dict) else {}
    return (is_corpus_import(session) and acted_of(session) is not None
            and str(session.get("user_id") or "") == str(curator)
            and not (ctx or {}).get("archived_at"))


def acted_clip(database: Any, curator: str, session_id: str, snippet_id: str) -> dict | None:
    """A clip of the founder's own acted recording, or None."""
    try:
        snippet = database.get_snippet_by_id(str(snippet_id))
    except Exception:
        logger.warning("acted clip %s was not read", snippet_id, exc_info=True)
        return None
    if not isinstance(snippet, dict) or str(snippet.get("session_id") or "") != str(session_id):
        return None
    if not _owned(database.v2_get_session_by_id(str(session_id)), curator):
        return None
    if type(snippet.get("duration_ms")) is not int or snippet["duration_ms"] <= 0:
        return None
    return snippet


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise Refusal("INVALID_ACTED", "Name the mistake.", 400)
    return value.strip()


def _paired_error(database: Any, curator: str, pair_of: Any) -> dict:
    """The founder's own acted error a correct recording answers."""
    session = database.v2_get_session_by_id(str(pair_of)) if pair_of else None
    acted = acted_of(session) or {}
    if not _owned(session, curator) or acted.get("role", "error") != "error":
        raise Refusal("INVALID_ACTED", "Record the error first.", 400)
    return acted


def start(database: Any, curator: str, upload: Any, form: Any) -> tuple[dict, int]:
    """POST: one acted recording into the import lane; 202 while it is
    written out. ``role`` "correct" with ``pair_of`` (the error's session)
    is the same line said the right way (N709): it takes its error's name
    and state."""
    from services.training_import_request import start_training_import
    state = form.get("state")
    language = (form.get("language") or "").strip().lower()
    role = form.get("role") or "error"
    if state not in STATES or language not in LANGUAGES or role not in ROLES or upload is None:
        raise Refusal("INVALID_ACTED", "Choose the state and record the mistake.", 400)
    kind = form.get("kind") or "error"
    if kind not in ("error", "praise"):
        raise Refusal("INVALID_ACTED", "Choose an error or a praise.", 400)
    acted: dict = {"state": state, "role": role, "kind": kind}
    if role == "correct":
        error = _paired_error(database, curator, form.get("pair_of"))
        acted.update(pattern=str(error.get("pattern") or ""), state=error.get("state") or state,
                     pair_of=str(form.get("pair_of")))
    else:
        acted["pattern"] = _text(form.get("pattern"), 100)
    return start_training_import(
        database, upload, {"speaker_label": SPEAKER_LABEL, "note": "Act it"},
        uploader_id=curator, topic=acted["pattern"], language=language, acted=acted,
    )


def _kept_vv(snippet: dict) -> dict | None:
    """The suite already stored on the clip. The poll never measures: Praat
    on this request is what left "Writing out your words…" waiting forever."""
    metrics = snippet.get("metrics")
    vv = metrics.get("vv") if isinstance(metrics, dict) else None
    return vv if isinstance(vv, dict) else None


def _clip(snippet: dict) -> dict | None:
    from services.corpus_coach_queue import playback_body
    from services.speaking_patterns import clip_words
    if type(snippet.get("duration_ms")) is not int or snippet["duration_ms"] <= 0:
        return None
    playback = playback_body(snippet)
    return {
        "snippet_id": str(snippet["id"]),
        "words": clip_words(snippet),
        "duration_ms": snippet["duration_ms"],
        "start_offset_ms": snippet.get("start_offset_ms") or 0,
        "src": playback["url"] if playback else None,
        # The suite the import thread stored. Never measured here.
        "vv": _kept_vv(snippet),
    }


def remember_suite(database: Any, session_id: str, session_context: dict | None,
                   audio: bytes | None = None) -> None:
    """Measure an acted recording's moments once, after the words are ready,
    so the writing-out screen is not waiting on Praat. ``audio`` is the
    upload already in memory; otherwise the clips are read back from storage.
    A failure is logged and swallowed: the words stay ready, and the pair
    screen says the cues could not be measured."""
    context = session_context or {}
    if not isinstance(context.get("acted"), dict):
        return
    try:
        from services import vv_suite
        language = str(context.get("language") or "pl")
        snippets = database.get_snippets_by_session(session_id) or []
        signal = None
        if audio:
            from services.audio_metrics import decode_audio_to_pcm
            signal = decode_audio_to_pcm(audio)
        if signal is not None:
            vv_suite.store_signal(database, snippets, signal, language)
        else:
            vv_suite.for_clips(database, snippets, language)
    except Exception:
        logger.warning("acted suite was not measured for %s", session_id, exc_info=True)


def _public(session: dict, acted: dict, status: str, clips: list, accepted: bool = False) -> dict:
    """One acted recording as the waiting room and the library read it.

    An existing pair (a correct recording points at it) counts as accepted,
    so pairs recorded before the library stay in the library. Removed rows
    stay in the database and are left out of both lists by the caller.
    """
    chosen = str(acted.get("snippet_id") or "")
    kept = next((clip for clip in clips if clip.get("snippet_id") == chosen), None)
    if kept is None and clips:
        kept = clips[0]
    kept = kept or {}
    return {
        "session_id": str(session.get("id") or ""),
        "state": acted.get("state"),
        "pattern": str(acted.get("pattern") or ""),
        "role": acted.get("role", "error"),
        "kind": acted.get("kind") or "error",
        "pair_of": acted.get("pair_of"),
        "snippet_id": acted.get("snippet_id") or kept.get("snippet_id"),
        "status": status,
        "created_at": session.get("created_at"),
        "clips": clips,
        "accepted": bool(acted.get("accepted_at")) or accepted,
        "removed": bool(acted.get("removed_at")),
        "vv": bool(kept.get("vv")),
        "duration_ms": kept.get("duration_ms") or 0,
        "words": kept.get("words") or "",
        "src": kept.get("src"),
    }


def _write_acted(database: Any, session: dict, acted: dict) -> None:
    """Store the acted marker. The import row and its audio stay."""
    context = dict(session.get("intake_context") or {})
    context["acted"] = acted
    if not database.takes.set_session_intake_context(str(session.get("id") or ""), context):
        raise Refusal("SERVER_ERROR", "Couldn’t open or save the pattern library. Try again.", 500)


def moment(database: Any, curator: str, session_id: str, action: str, body: dict | None = None) -> dict:
    """Measure, accept, or remove one acted moment. Nothing is dropped.

    Measure stores the VV suite the picker reads. Accept keeps the moment
    in the library. Remove hides it from both lists and leaves the row.
    """
    from datetime import datetime, timezone
    session = database.v2_get_session_by_id(str(session_id))
    if not _owned(session, curator):
        raise Refusal("NOT_FOUND", "Couldn’t open that recording. Try again.", 404)
    acted = dict(acted_of(session) or {})
    if action == "measure":
        remember_suite(database, str(session_id), session.get("intake_context"))
        return one(database, curator, session_id)
    if action == "accept":
        if not (body or {}).get("played"):
            raise Refusal("INVALID_ACTED", "Play the after before you accept it.", 400)
        from services import acted_after
        acted_after.accept(database, curator, str(session_id), (body or {}).get("preview"))
        return one(database, curator, session_id)
    if action == "remove":
        acted["removed_at"] = datetime.now(timezone.utc).isoformat()
        _write_acted(database, session, acted)
        return {"session_id": str(session_id), "removed": True}
    raise Refusal("INVALID_ACTED", "Choose what to do with this moment.", 400)


def one(database: Any, curator: str, session_id: str) -> dict:
    """One acted recording, for the screen that waits while its words are
    written out. The stored words and any suite already measured. It does
    not measure, and it does not open the other recordings. The mistake and
    the right way are the same shape."""
    session = database.v2_get_session_by_id(str(session_id))
    if not _owned(session, curator):
        raise Refusal("NOT_FOUND", "Couldn’t open that recording. Try again.", 404)
    acted = acted_of(session) or {}
    status = session.get("analysis_state") or "ready"
    clips: list[dict] = []
    if status == "ready":
        snippets = database.get_snippets_by_session(str(session_id)) or []
        clips = [clip for clip in (_clip(s) for s in snippets) if clip]
    return _public(session, acted, status, clips, accepted=False)


def choose(database: Any, curator: str, session_id: Any, snippet_id: Any) -> dict:
    """The moment kept from a longer acted recording (N711). Stored on the
    acted marker the import already has. No new table."""
    from routes.v2.common import _is_valid_uuid
    kept = "Couldn’t open or save the pattern library. Try again."
    if not all(_is_valid_uuid(str(value or "")) for value in (session_id, snippet_id)):
        raise Refusal("INVALID_ACTED", kept, 400)
    session = database.v2_get_session_by_id(str(session_id))
    if not _owned(session, curator) or not acted_clip(database, curator, str(session_id), str(snippet_id)):
        raise Refusal("NOT_FOUND", kept, 404)
    acted = dict(acted_of(session) or {})
    acted["snippet_id"] = str(snippet_id)
    context = dict((session or {}).get("intake_context") or {})
    context["acted"] = acted
    if not database.takes.set_session_intake_context(str(session_id), context):
        raise Refusal("SERVER_ERROR", kept, 500)
    return {"session_id": str(session_id), "snippet_id": str(snippet_id)}


def listing(database: Any, curator: str) -> dict:
    """GET: the founder's acted recordings, newest first, with their clips
    once written out, and every mistake name they have used."""
    rows = database.takes.list_training_import_sessions(
        user_id=curator, limit=LIST_LIMIT, offset=0) or []
    recordings, names = [], []
    for row in rows:
        if not _owned(row, curator):
            continue
        acted = acted_of(row) or {}
        name = str(acted.get("pattern") or "")
        if name and name not in names and acted.get("role", "error") == "error":
            names.append(name)
        status = row.get("analysis_state") or "ready"
        clips = []
        if status == "ready":
            snippets = database.get_snippets_by_session(str(row["id"])) or []
            clips = [clip for clip in (_clip(s) for s in snippets) if clip]
        recordings.append(_public(row, acted, status, clips, accepted=False))
    paired = {str(item.get("pair_of") or "") for item in recordings if item.get("role") == "correct"}
    kept = []
    for item in recordings:
        accepted = bool(item.get("accepted")) or item["session_id"] in paired
        if item.get("removed"):
            continue
        item["accepted"] = accepted
        kept.append(item)
    return {"recordings": kept, "names": names, "states": list(STATES)}

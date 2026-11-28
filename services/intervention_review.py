"""The founder's review of one clip's intervention (N713).

Approve keeps the audio he heard. Reject keeps his reason. Correct keeps a
recording or an upload of his own. The audio is stored under the import's
prefix. The chain sits on the clip's metrics: this moment's VV suite, the
kept intervention's VV suite, and the pair that was matched. No new table.
An approved one can be read later as another right-way example.
"""
from __future__ import annotations

import logging
from typing import Any

from services.refusal import Refusal

logger = logging.getLogger(__name__)

_KEPT = "Couldn’t open or save the pattern library. Try again."
_DECISIONS = ("approve", "reject", "correct")
_MAX_AUDIO = 3_000_000
_PREFIX = "willab_lab"


def _side(recording: Any) -> dict | None:
    if not isinstance(recording, dict):
        return None
    return {"session_id": str(recording.get("session_id") or ""),
            "snippet_id": str(recording.get("snippet_id") or "")}


def chain(pair: dict | None, *, status: str, kept_by: str, pattern: str, line: str,
          reason: str | None, audio_key: str | None, suite: dict | None) -> dict:
    """One clip's moment, its intervention, and the pair that was matched."""
    return {
        "version": "iv-1", "status": status, "kept_by": kept_by, "pattern": pattern,
        "line": line, "reason": reason or None, "audio_key": audio_key, "vv": suite,
        "pair": {"error": _side((pair or {}).get("error")),
                 "correct": _side((pair or {}).get("correct"))},
    }


def as_recordings(snippet_id: str, moment: Any, review: Any) -> list[dict]:
    """An approved intervention as an error moment and its right way."""
    if not isinstance(review, dict) or review.get("status") != "approved":
        return []
    if not isinstance(review.get("vv"), dict) or not isinstance(moment, dict):
        return []
    key = f"clip:{snippet_id}"
    pattern = str(review.get("pattern") or "")
    line = str(review.get("line") or "")
    return [
        {"session_id": key, "pattern": pattern, "role": "error", "snippet_id": snippet_id,
         "clips": [{"snippet_id": snippet_id, "vv": moment, "words": line}]},
        {"session_id": f"{key}:right", "pattern": pattern, "role": "correct", "pair_of": key,
         "snippet_id": snippet_id,
         "clips": [{"snippet_id": snippet_id, "vv": review["vv"], "words": line}]},
    ]


def evidence(database: Any, curator: str, skip: str = "") -> list[dict]:
    """Approved interventions the matcher can read beside the acted pairs."""
    from services.acted_examples import LIST_LIMIT, acted_of
    rows = database.takes.list_training_import_sessions(
        user_id=curator, limit=LIST_LIMIT, offset=0) or []
    out: list[dict] = []
    for row in rows:
        if acted_of(row):
            continue
        for snippet in database.get_snippets_by_session(str(row["id"])) or []:
            if str(snippet.get("id") or "") == skip:
                continue
            metrics = snippet.get("metrics") if isinstance(snippet.get("metrics"), dict) else {}
            out.extend(as_recordings(str(snippet.get("id") or ""), metrics.get("vv"),
                                     metrics.get("intervention")))
    return out


def _extension(content_type: str) -> str:
    if "mpeg" in content_type or "mp3" in content_type:
        return ".mp3"
    if "webm" in content_type:
        return ".webm"
    return ".wav"


def _store(session: str, snippet: str, audio: bytes, content_type: str) -> str:
    from services.coach_video_storage import default_media_bucket, put_coach_object_bytes
    key = f"{_PREFIX}/{session}/intervention_{snippet}{_extension(content_type)}"
    try:
        put_coach_object_bytes(default_media_bucket(), key, audio, content_type or "audio/wav")
    except Exception:
        logger.warning("intervention audio was not stored", exc_info=True)
        raise Refusal("SERVER_ERROR", _KEPT, 500) from None
    return key


def _write(database: Any, clip: dict, record: dict) -> None:
    metrics = dict(clip.get("metrics") or {}) if isinstance(clip.get("metrics"), dict) else {}
    metrics["intervention"] = record
    if not database.update_snippet_metrics_blob(str(clip.get("id") or ""), metrics):
        raise Refusal("SERVER_ERROR", _KEPT, 500)


def keep(database: Any, clip: dict, *, session: str, pattern: str, deviation: dict,
         recordings: list[dict], language: str, decision: str, line: str, reason: str | None,
         audio: bytes | None, content_type: str, kept_by: str) -> dict:
    """Record the founder's decision on this clip. Approve and correct keep
    the audio and its VV suite. Reject keeps the reason."""
    from services.audio_metrics import decode_audio_to_pcm
    from services.intervention_vv import closest_pair
    from services.vv_suite import SAMPLE_RATE, measure
    if decision not in _DECISIONS:
        raise Refusal("INVALID_PATTERN", "Choose what you heard.", 400)
    pair = closest_pair(deviation, recordings, pattern)
    if decision == "reject":
        record = chain(pair, status="rejected", kept_by=kept_by or "generated", pattern=pattern,
                       line=line, reason=(reason or "")[:500], audio_key=None, suite=None)
        _write(database, clip, record)
        return record
    if not audio or len(audio) > _MAX_AUDIO:
        raise Refusal("INVALID_PATTERN", _KEPT, 400)
    sig = decode_audio_to_pcm(audio)
    if sig is None or len(sig) < SAMPLE_RATE // 2:
        raise Refusal("INVALID_PATTERN", _KEPT, 400)
    suite = measure(sig, line, language)
    key = _store(session, str(clip.get("id") or ""), audio, content_type or "audio/wav")
    record = chain(pair, status="approved",
                   kept_by="corrected" if decision == "correct" else (kept_by or "generated"),
                   pattern=pattern, line=line, reason=None, audio_key=key, suite=suite)
    _write(database, clip, record)
    return record

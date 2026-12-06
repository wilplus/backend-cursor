"""One VV baseline per speaker (N718, step 1).

Private reference calculated from measured, saved speech. Existing rows
remain readable for comparisons and deletion.
"""
from __future__ import annotations

import logging
import math
from typing import Any

logger = logging.getLogger(__name__)

READY_SECONDS = 60.0
VERSION = "vv-2"


def blank() -> dict:
    """Step 1. An empty baseline. The later clip slots are present and unused."""
    return {
        "version": VERSION,
        "speech_seconds": 0.0,
        "cues": {},
        "energy_low": None,
        "energy_high": None,
        "feeling_positive": None,
        "feeling_negative": None,
        "listeners": {},
        "appraisal": False,
        "ready_announced": False,
    }


def ready(record: Any) -> bool:
    """Step 1. True once sixty seconds of neutral speech have a few cues."""
    if not isinstance(record, dict):
        return False
    seconds = record.get("speech_seconds")
    cues = record.get("cues")
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return False
    if not isinstance(cues, dict) or len(cues) < 3:
        return False
    return float(seconds) >= READY_SECONDS


def screen(database: Any, user_id: str) -> dict:
    """Older clients can read status without reactivating baseline setup."""
    record = load(database, user_id) or {}
    return {"ready": ready(record), "progress": min(1.0, max(0.0, record.get("speech_seconds", 0.0) / READY_SECONDS)),
            "recording_locked": False}


def _timed_speech(words: list[dict], limit: float) -> float:
    """Sum signed transcript word spans, merging overlaps and excluding gaps."""
    total = end = 0.0
    for word in sorted(words, key=lambda item: item["start"]):
        start, stop = max(end, word["start"]), min(limit, word["end"])
        if stop > start:
            total += stop - start
            end = stop
    return total


def warmup_evidence(analysis: dict, *, max_seconds: float = 120.0) -> dict | None:
    """Private, measured contribution consumed when the audio row is saved."""
    from services.chat_mode import is_skip
    from services.chat_voice_attempt import _words
    from services.moment_picker_vv import flat
    from services.plan_flow import MIN_VOICED_SEC

    transcript = str(analysis.get("transcript") or "").strip()
    if not transcript or is_skip(transcript):
        return None
    metrics = analysis.get("metrics") or {}
    voiced = metrics.get("voiced_duration_sec", 0)
    duration = (metrics.get("vv") or {}).get("vocal", {}).get("duration_s", 0)
    cues = flat({"vocal": (metrics.get("vv") or {}).get("vocal")})
    if not voiced or not duration or not cues:
        return None
    timing = analysis.get("verbal_cues") or {}
    words = _words(timing.get("words"))
    segments = _words(timing.get("speech_segments"), text_limit=1200) if not words else []
    speech = _timed_speech(words or segments, duration)
    if segments:
        # A segment is coarser than a word span. Bound it by the amount of
        # recognized speech so a long background gap cannot fill the meter.
        speech = min(speech, 1.5 * sum(len(segment["word"].split()) for segment in segments))
    seconds = round(min(max_seconds, voiced, speech), 3)
    return {"seconds": seconds, "cues": cues} if seconds >= MIN_VOICED_SEC else None


def normalise(suite: Any, record: Any) -> dict[str, float] | None:
    """Step 6. One moment's cues as distance from this speaker's baseline.

    None when the baseline is not ready, so the caller can use the take's
    own middle instead. Library pairs are not touched here.
    """
    from services.moment_picker_vv import SCALES, flat

    if not ready(record):
        return None
    heard = flat(suite)
    cues = record.get("cues") if isinstance(record, dict) else None
    if not isinstance(cues, dict) or not heard:
        return None
    out: dict[str, float] = {}
    for key, value in heard.items():
        slot = cues.get(key)
        if not isinstance(slot, dict):
            continue
        mean = slot.get("mean")
        sd = slot.get("sd")
        if not isinstance(mean, (int, float)) or isinstance(mean, bool):
            continue
        spread = float(sd) if isinstance(sd, (int, float)) and not isinstance(sd, bool) else 0.0
        spread = max(spread, SCALES.get(key, 1.0) * 0.5)
        if spread and math.isfinite(spread):
            out[key] = (value - float(mean)) / spread
    return out or None


def _row_to_record(row: dict) -> dict:
    record = blank()
    record.update({
        "version": row.get("version") or VERSION,
        "speech_seconds": float(row.get("speech_seconds") or 0.0),
        "cues": row.get("cues") if isinstance(row.get("cues"), dict) else {},
        "energy_low": row.get("energy_low"),
        "energy_high": row.get("energy_high"),
        "feeling_positive": row.get("feeling_positive"),
        "feeling_negative": row.get("feeling_negative"),
        "listeners": row.get("listeners") if isinstance(row.get("listeners"), dict) else {},
        "appraisal": bool(row.get("appraisal")),
        "ready_announced": bool(row.get("ready_announced")),
        "setup_continued": bool(row.get("setup_continued")),
        "setup_attempted": bool(row.get("setup_attempted")),
        "setup_sample": row.get("setup_sample"),
    })
    return record


def load(database: Any, user_id: str) -> dict | None:
    """Step 1. The stored baseline, or None when this speaker has none yet."""
    getter = getattr(database, "get_user_vv_baseline", None)
    if getter is None or not user_id:
        return None
    try:
        row = getter(str(user_id))
    except Exception:
        logger.warning("vv baseline: read failed user=%s", user_id, exc_info=True)
        return None
    if not isinstance(row, dict):
        return None
    return _row_to_record(row)


def save(database: Any, user_id: str, record: dict) -> bool:
    """Step 1. Write the one baseline row. False when the store is missing."""
    writer = getattr(database, "upsert_user_vv_baseline", None)
    if writer is None or not user_id:
        return False
    try:
        return bool(writer(str(user_id), record))
    except Exception:
        logger.warning("vv baseline: write failed user=%s", user_id, exc_info=True)
        return False


def mark_appraisal(database: Any, user_id: str) -> None:
    """Step 3. An intervention was shown, or practice started."""
    record = load(database, user_id) or blank()
    if record.get("appraisal"):
        return
    save(database, user_id, {"appraisal": True})


def remember_listener(database: Any, user_id: str, presentation_id: str,
                      listener: str, setting: str, *, followup: bool = False,
                      asked: bool = False) -> None:
    """Step 7. Keep who listens, and where, for this presentation.

    ``asked`` means the question has been put and the answer has not arrived.
    """
    record = load(database, user_id) or blank()
    listeners = dict(record.get("listeners") or {})
    listeners[presentation_id or "default"] = {
        "listener": listener.strip(), "setting": setting.strip(),
        "followup": followup, "asked": asked,
    }
    save(database, user_id, {"listeners": listeners})


def listener_for(record: Any, presentation_id: str) -> dict | None:
    """Step 7. The remembered listener for this presentation, if it is clear."""
    if not isinstance(record, dict):
        return None
    listeners = record.get("listeners")
    if not isinstance(listeners, dict):
        return None
    found = listeners.get(presentation_id or "default")
    if not isinstance(found, dict):
        return None
    if not str(found.get("listener") or "").strip() and not found.get("asked"):
        return None
    return found

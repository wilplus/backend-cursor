"""One VV baseline per speaker (N718, step 1).

The mean and spread of every VV-suite cue, and the seconds of neutral
speech they were built from. Energy and feeling clips have columns and
stay empty until a later step. Nothing here is shown as a number.
"""
from __future__ import annotations

import logging
import math
from typing import Any

logger = logging.getLogger(__name__)

READY_SECONDS = 60.0
VERSION = "vv-1"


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


def progress(record: Any) -> float:
    """Step 4. How full the warm-up is, from 0 to 1. Not a score."""
    if not isinstance(record, dict):
        return 0.0
    seconds = record.get("speech_seconds")
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return 0.0
    return max(0.0, min(1.0, float(seconds) / READY_SECONDS))


def public(record: Any) -> dict:
    """Step 4. What a screen may see: ready, and how full the bar is."""
    return {"ready": ready(record), "progress": round(progress(record), 3)}


def screen(database: Any, user_id: str) -> dict:
    """Steps 4 and 5. The bar, and whether official recording is still locked."""
    view = public(load(database, user_id))
    view["recording_locked"] = recording_locked(database, user_id)
    return view


def fold(record: dict, suite: dict, seconds: float) -> dict:
    """Step 1. Add one answer's cues. Mean and spread update in place."""
    from services.moment_picker_vv import flat

    nxt = dict(record)
    cues = dict(nxt.get("cues") or {})
    heard = flat(suite)
    for key, value in heard.items():
        slot = dict(cues.get(key) or {"mean": 0.0, "m2": 0.0, "n": 0})
        n = int(slot.get("n") or 0) + 1
        delta = value - float(slot.get("mean") or 0.0)
        mean = float(slot.get("mean") or 0.0) + delta / n
        m2 = float(slot.get("m2") or 0.0) + delta * (value - mean)
        slot.update(mean=mean, m2=m2, n=n, sd=(m2 / n) ** 0.5 if n else 0.0)
        cues[key] = slot
    nxt["cues"] = cues
    nxt["speech_seconds"] = float(nxt.get("speech_seconds") or 0.0) + max(0.0, float(seconds))
    return nxt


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
    record["appraisal"] = True
    save(database, user_id, record)


def absorb_answer(database: Any, user_id: str, audio: bytes, transcript: str,
                   language: str, seconds: float) -> dict:
    """Step 4. Measure this neutral answer and add it, unless it is a skip.

    A ready baseline is left as it is. The returned view is what a screen
    may see, plus ``just_ready`` when this answer crossed the line.
    """
    from services.chat_mode import is_skip

    record = load(database, user_id) or blank()
    view = public(record)
    if ready(record) or is_skip(transcript) or seconds <= 0 or not audio:
        view["just_ready"] = False
        return view
    suite = _measure(audio, transcript, language)
    if suite is None:
        view["just_ready"] = False
        return view
    folded = fold(record, suite, seconds)
    was = ready(record)
    save(database, user_id, folded)
    view = public(folded)
    view["just_ready"] = ready(folded) and not was
    return view


def _measure(audio: bytes, transcript: str, language: str) -> dict | None:
    """Step 4. The VV suite of one warm-up answer, or None."""
    try:
        import numpy as np

        from services.audio_metrics import decode_audio_to_pcm
        from services.vv_suite import SAMPLE_RATE, measure

        pcm = decode_audio_to_pcm(audio)
        if pcm is None or len(np.asarray(pcm)) < SAMPLE_RATE // 2:
            return None
        return measure(np.asarray(pcm), transcript, language or "pl")
    except Exception:
        logger.warning("vv baseline: an answer could not be measured", exc_info=True)
        return None


def remember_listener(database: Any, user_id: str, presentation_id: str,
                      listener: str, setting: str, *, followup: bool = False) -> None:
    """Step 7. Keep who listens, and where, for this presentation."""
    record = load(database, user_id) or blank()
    listeners = dict(record.get("listeners") or {})
    listeners[presentation_id or "default"] = {
        "listener": listener.strip(), "setting": setting.strip(), "followup": followup,
    }
    record["listeners"] = listeners
    save(database, user_id, record)


def listener_for(record: Any, presentation_id: str) -> dict | None:
    """Step 7. The remembered listener for this presentation, if it is clear."""
    if not isinstance(record, dict):
        return None
    listeners = record.get("listeners")
    if not isinstance(listeners, dict):
        return None
    found = listeners.get(presentation_id or "default")
    if not isinstance(found, dict) or not str(found.get("listener") or "").strip():
        return None
    return found


def has_earlier_takes(database: Any, user_id: str | None) -> bool:
    """Step 5. Whether this speaker already has an official take.

    Unknown is treated as yes, so a missing read does not lock anyone in.
    """
    if not user_id:
        return False
    try:
        sessions = database.takes.v2_list_user_lab_sessions(str(user_id), limit=1) or []
    except Exception:
        logger.warning("vv baseline: earlier takes could not be read", exc_info=True)
        return True
    return bool(sessions)


def recording_locked(database: Any, user_id: str | None) -> bool:
    """Step 5. A new speaker cannot start an official take until the baseline exists.

    Someone who already has a take is not locked. A missing store is not a lock.
    """
    if not user_id or getattr(database, "get_user_vv_baseline", None) is None:
        return False
    try:
        record = load(database, str(user_id))
    except Exception:
        logger.warning("vv baseline: the lock could not be read", exc_info=True)
        return False
    if ready(record):
        return False
    return not has_earlier_takes(database, user_id)


def announce_ready(database: Any, user_id: str) -> None:
    """Step 4. The ready line has been said, so it is not said again."""
    record = load(database, user_id) or blank()
    record["ready_announced"] = True
    save(database, user_id, record)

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
VERSION = "vv-2"
SETUP_SECONDS = 300.0
SETUP_REFS = ("energy_low", "energy_high", "feeling_positive", "feeling_negative")
SETUP_ENERGY = {"low", "medium", "high", "unsure"}
SETUP_FEELING = {"pleasant", "neutral", "unpleasant", "mixed", "unsure"}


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


def _pending_setup_report(record: dict) -> dict | None:
    sample = record.get("setup_sample")
    if not isinstance(sample, dict) or not sample.get("turn") or "feeling" in sample:
        return None
    return {"turn": sample["turn"], "kind": "feeling" if "energy" in sample else "energy"}


def setup_ready(record: Any) -> bool:
    if not ready(record):
        return False
    if record.get("version") != VERSION:
        return True
    return (record["speech_seconds"] >= SETUP_SECONDS and not _pending_setup_report(record)
            and all(isinstance(record.get(key), dict) and record[key].get("cues") for key in SETUP_REFS))


def setup_can_record(record: Any) -> bool:
    return bool(isinstance(record, dict) and (record.get("setup_continued") or setup_ready(record)))


def progress(record: Any) -> float:
    """Step 4. How full the warm-up is, from 0 to 1. Not a score."""
    if not isinstance(record, dict):
        return 0.0
    seconds = record.get("speech_seconds")
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return 0.0
    duration = SETUP_SECONDS if record.get("version") == VERSION else READY_SECONDS
    return min(1.0, max(0.0, float(seconds) / duration))


def public(record: Any) -> dict:
    """Step 4. What a screen may see: ready, and how full the bar is."""
    return {"ready": ready(record), "progress": round(progress(record), 3)}


def screen(database: Any, user_id: str) -> dict:
    """Steps 4 and 5. The bar, and whether official recording is still locked."""
    record = load(database, user_id)
    view = public(record)
    first_take = not has_earlier_takes(database, user_id)
    seconds = float((record or {}).get("speech_seconds") or 0)
    complete = setup_can_record(record)
    report = _pending_setup_report(record or {}) if first_take and not complete else None
    return {
        **view, "first_take": first_take, "recording_locked": first_take and not complete,
        "remaining_s": max(0, int(math.ceil(SETUP_SECONDS - seconds))),
        "can_continue": first_take and not complete and not report and (seconds > 0 or bool((record or {}).get("setup_attempted"))),
        "report": report,
    }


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
    cues = flat(metrics.get("vv"))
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
    save(database, user_id, {"listeners": listeners})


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
    if setup_can_record(record):
        return False
    return not has_earlier_takes(database, user_id)


def announce_ready(database: Any, user_id: str) -> None:
    """Step 4. The ready line has been said, so it is not said again."""
    save(database, user_id, {"ready_announced": True})


def upload_energy_references(audio: bytes, analysis: dict, message_id: str) -> dict:
    """Relative delivery within verified speech windows of one uploaded source."""
    from statistics import median
    import numpy as np

    from services.audio_metrics import SAMPLE_RATE, decode_audio_to_pcm
    from services.moment_picker_vv import flat
    from services.vv_suite import measure

    timing = (analysis.get("verbal_cues") or {}).get("words") or []
    if not timing:
        return {}
    pcm = decode_audio_to_pcm(audio, max_seconds=901)
    if pcm is None or len(pcm) > 900 * SAMPLE_RATE:
        return {}
    windows = []
    for start in range(0, len(pcm) // SAMPLE_RATE, 20):
        end = min(start + 20, len(pcm) / SAMPLE_RATE)
        words = [word for word in timing if start <= word["start"] < word["end"] <= end]
        voiced = _timed_speech(words, end)
        samples = pcm[start * SAMPLE_RATE:int(end * SAMPLE_RATE)]
        if voiced < 8 or np.mean(np.abs(samples) >= .995) > .01:
            continue
        suite = measure(samples, " ".join(word["word"] for word in words), analysis["language"])
        cues = flat(suite)
        loudness = (suite.get("vocal") or {}).get("loudness_mean_db")
        if isinstance(loudness, (int, float)) and math.isfinite(loudness):
            cues["loudness_mean_db"] = float(loudness)
        if all(key in cues for key in ("pitch_mean_st", "loudness_mean_db", "speech_rate_wpm")):
            windows.append({"cues": cues, "seconds": voiced, "start_s": start, "end_s": end,
                            "message_id": message_id, "source": "acoustic_within_recording"})
    return _separated_energy(windows, median) if len(windows) >= 4 else {}


def _separated_energy(windows: list[dict], median: Any) -> dict:
    scales = {"pitch_mean_st": 2, "loudness_mean_db": 3, "speech_rate_wpm": 24}
    middle = {key: median(window["cues"][key] for window in windows) for key in scales}

    def shifts(window):
        return {key: (window["cues"][key] - middle[key]) / scale for key, scale in scales.items()}

    ranked = sorted(windows, key=lambda window: sum(shifts(window).values()))
    found = {}
    if sum(value <= -.75 for value in shifts(ranked[0]).values()) >= 2:
        found["energy_low"] = ranked[0]
    if sum(value >= .75 for value in shifts(ranked[-1]).values()) >= 2:
        found["energy_high"] = ranked[-1]
    return found


def setup_report(database: Any, user: str, turn: str, kind: str, value: str) -> bool:
    """Save a self-report on the saved clip that the current question refers to."""
    options = {"energy": SETUP_ENERGY, "feeling": SETUP_FEELING}
    if value not in options.get(kind, set()):
        return False
    result = database.client.rpc("save_voice_setup_report_v1", {
        "p_owner": user, "p_turn": turn, "p_kind": kind, "p_value": value,
    }).execute()
    return result.data is True

"""One VV baseline per speaker (N718, step 1; N780).

Private reference calculated from measured, saved speech. Chat voice
answers and the kept clips of official Takes both feed the one row.
Existing rows remain readable for comparisons and deletion. The values
stay internal (AC-9): ``screen`` is the only speaker-facing read.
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


# N780. The speaker's own middle. Private (AC-9): nothing here belongs on a
# speaker payload. Fewer than this many samples of one kind cannot be told.
MIN_SAMPLES = 5
SPOT_VERSION = "spot-1"
# Provisional until the founder sets the amount from blind labels (N780).
# One spread toward the middle. Not calibrated.
CLOSER_TO_NORMAL_VERSION = "closer-provisional-1"
CLOSER_TO_NORMAL_SPREADS = 1.0
#: Voice measures. Loudness level is kept as well as the cues the picker scales.
VOICE_MEASURES = {
    "speed": "speech_rate_wpm", "speech_rate_wpm": "speech_rate_wpm",
    "pitch": "pitch_mean_st", "pitch_mean_st": "pitch_mean_st",
    "jitter": "jitter_local", "jitter_local": "jitter_local",
    "shimmer": "shimmer_local", "shimmer_local": "shimmer_local",
    "hnr": "hnr_db", "hnr_db": "hnr_db",
    "loudness": "loudness_mean_db", "loudness_mean_db": "loudness_mean_db",
    "loudness_sd_db": "loudness_sd_db", "loudness_end_drop_db": "loudness_end_drop_db",
}
#: A floor under the middle half, the same job as ``normalise``'s scale. A
#: tiny spread must not blow a comparison up. Not a tuned cutoff.
SPOT_SCALES = {
    "sentence_gap": 0.2, "comma_gap": 0.2, "mid_sentence_gap": 0.15, "longest_gaps": 0.3,
    "stretch_seconds": 1.0, "stretch_words": 3.0, "syllable_time": 0.08, "filler_rate": 2.0,
}
GAP_KIND = {"sentence_gap": "sentence_end", "comma_gap": "comma", "mid_sentence_gap": "mid_sentence"}
TREMBLE_CUES = ("pitch_mean_st", "jitter_local", "shimmer_local", "hnr_db", "loudness_mean_db")


def fold_contribution(record: dict | None, contribution: dict, step: int) -> dict:
    """Add or remove one Take's clip samples.

    The same running average as ``change_vv_take_samples``: one sample per
    kept clip, speech seconds once. Removing walks the clips backward so it
    undoes the add.
    """
    base = dict(record or blank())
    cues = {key: dict(slot) for key, slot in (base.get("cues") or {}).items() if isinstance(slot, dict)}
    samples = [sample for sample in (contribution.get("samples") or []) if isinstance(sample, dict)]
    if step < 0:
        samples.reverse()
    for sample in samples:
        heard = sample.get("cues")
        if not isinstance(heard, dict):
            continue
        for key, measured in heard.items():
            folded = _fold_cue(cues.get(key), measured, step)
            if folded is None:
                cues.pop(key, None)
            else:
                cues[key] = folded
    seconds = contribution.get("seconds")
    added = float(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else 0.0
    speech = round(float(base.get("speech_seconds") or 0.0) + step * added, 3)
    base["cues"] = cues
    base["speech_seconds"] = max(speech, 0.0)
    return base


def _fold_cue(slot: dict | None, measured: Any, step: int) -> dict | None:
    if isinstance(measured, bool) or not isinstance(measured, (int, float)) or not math.isfinite(measured):
        return slot
    stats = slot if isinstance(slot, dict) else {}
    count = int(stats.get("n") or 0) + step
    if count <= 0:
        return None
    previous = float(stats.get("mean") or 0.0)
    mean = previous + step * (float(measured) - previous) / count
    moment = float(stats.get("m2") or 0.0) + step * (float(measured) - previous) * (float(measured) - mean)
    moment = max(moment, 0.0)
    return {"n": count, "mean": mean, "m2": moment, "sd": math.sqrt(moment / count)}


def baseline_before(database: Any, user_id: str, take_id: str) -> dict | None:
    """The voice reference as it stood before this Take was added (N780)."""
    record = load(database, user_id)
    from services.speaker_normal import contribution_row

    row = contribution_row(database, take_id)
    if not isinstance(record, dict) or not isinstance(row, dict) or not row.get("applied"):
        return record
    body = row.get("contribution")
    if not isinstance(body, dict):
        return record
    return fold_contribution(record, body, -1)


def _numbers(values: list) -> list[float]:
    return [float(value) for value in values
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)]


def _median(ordered: list[float]) -> float:
    count = len(ordered)
    mid = count // 2
    if count % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def _iqr(ordered: list[float]) -> float:
    """Width of the middle half."""
    count = len(ordered)
    if count < 2:
        return 0.0

    def at(fraction: float) -> float:
        point = (count - 1) * fraction
        low = int(point)
        high = min(low + 1, count - 1)
        return ordered[low] + (ordered[high] - ordered[low]) * (point - low)

    return at(0.75) - at(0.25)


def _summarise(values: list, scale: float) -> dict | None:
    numbers = _numbers(values)
    if len(numbers) < MIN_SAMPLES:
        return None
    ordered = sorted(numbers)
    return {"middle": _median(ordered), "spread": max(_iqr(ordered), scale * 0.5), "n": len(numbers)}


def _rank(values: list[float], value: float) -> float:
    below = sum(item < value for item in values)
    equal = sum(item == value for item in values)
    return (below + 0.5 * equal) / len(values)


def _cue_key(measure: str) -> str | None:
    if measure in VOICE_MEASURES:
        return VOICE_MEASURES[measure]
    from services.moment_picker_vv import SCALES
    if measure in SCALES:
        return measure
    return None


def _voice_slot(record: dict | None, key: str) -> dict | None:
    if not isinstance(record, dict) or not ready(record):
        return None
    slot = (record.get("cues") or {}).get(key)
    if not isinstance(slot, dict) or int(slot.get("n") or 0) < MIN_SAMPLES:
        return None
    mean = slot.get("mean")
    if isinstance(mean, bool) or not isinstance(mean, (int, float)):
        return None
    return slot


def _spread_of(slot: dict, key: str) -> float:
    from services.moment_picker_vv import SCALES
    sd = slot.get("sd")
    spread = float(sd) if isinstance(sd, (int, float)) and not isinstance(sd, bool) else 0.0
    return max(spread, SCALES.get(key, 1.0) * 0.5)


def _own_clip_values(database: Any, take_id: str, key: str, excluded=None) -> list[float]:
    from services.speaker_normal import contribution_row

    row = contribution_row(database, take_id)
    body = row.get("contribution") if isinstance(row, dict) else None
    samples = body.get("samples") if isinstance(body, dict) else None
    if not isinstance(samples, list):
        return []
    values = []
    for sample in samples:
        if excluded and isinstance(sample, dict) and str(sample.get("snippet_id")) in excluded:
            continue
        cues = sample.get("cues") if isinstance(sample, dict) else None
        if isinstance(cues, dict) and key in cues:
            values.append(cues[key])
    return values


def _voice_summary(database: Any, user_id: str, key: str, take_id: str) -> dict | None:
    from services.moment_picker_vv import SCALES

    slot = _voice_slot(baseline_before(database, user_id, take_id), key)
    if slot is not None:
        return {"middle": float(slot["mean"]), "spread": _spread_of(slot, key), "n": int(slot["n"])}
    return _summarise(_own_clip_values(database, take_id, key), SCALES.get(key, 1.0))


def _ranges_of(raw: Any) -> list[tuple[float, float]]:
    rows = raw if isinstance(raw, list) else [raw]
    spans = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        start, end = item.get("start"), item.get("end")
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and not isinstance(start, bool):
            spans.append((float(start), float(end)))
    return spans


def _inside(time: Any, spans: list[tuple[float, float]]) -> bool:
    if isinstance(time, bool) or not isinstance(time, (int, float)):
        return False
    return any(start <= float(time) < end for start, end in spans)


def _kept_items(items: Any, spans: list[tuple[float, float]]) -> list[dict]:
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict) and not _inside(item.get("time"), spans)]


def _excluded(row: dict, take_id: str, leave_out: Any) -> list[tuple[float, float]]:
    spans = _ranges_of(row.get("flagged"))
    if str(row.get("take_id")) == str(take_id):
        spans.extend(_ranges_of(leave_out))
    return spans


def _longest_tenth(lengths: list[float]) -> list[float]:
    if not lengths:
        return []
    ordered = sorted(lengths, reverse=True)
    count = max(1, math.ceil(len(ordered) / 10))
    return ordered[:count]


def _word_times(row: dict, spans: list[tuple[float, float]]) -> list[float]:
    times = row.get("word_times")
    if not isinstance(times, list):
        return []
    return [float(time) for time in times if not _inside(time, spans)
            and isinstance(time, (int, float)) and not isinstance(time, bool)]


def _filler_figures(row: dict, spans: list[tuple[float, float]]) -> tuple[float | None, float | None]:
    times = _word_times(row, spans)
    fillers = _kept_items(row.get("fillers"), spans)
    if not times:
        return None, None
    rate = len(fillers) * 100 / len(times)
    content = len(times) - len(fillers)
    if content < 1:
        return rate, None
    direct = sum(1 for item in fillers if item.get("before_word") is True)
    return rate, direct / content


def _spot_values(row: dict, measure: str, spans: list[tuple[float, float]]) -> list:
    if measure in GAP_KIND:
        kind = GAP_KIND[measure]
        return [item.get("seconds") for item in _kept_items(row.get("gaps"), spans) if item.get("kind") == kind]
    if measure == "longest_gaps":
        lengths = [item.get("seconds") for item in _kept_items(row.get("gaps"), spans)]
        return _longest_tenth(_numbers(lengths))
    if measure == "stretch_seconds":
        return [item.get("seconds") for item in _kept_items(row.get("stretches"), spans)]
    if measure == "stretch_words":
        return [item.get("words") for item in _kept_items(row.get("stretches"), spans)]
    if measure == "syllable_time":
        return [item.get("seconds") for item in _kept_items(row.get("syllable_times"), spans)]
    if measure == "filler_rate":
        rate, _share = _filler_figures(row, spans)
        return [] if rate is None else [rate]
    return []


def _row_stamp(row: dict) -> tuple:
    return (str(row.get("created_at") or ""), str(row.get("take_id") or ""))


def _spot_window(database: Any, rows: list[dict], take_id: str) -> list[dict]:
    """This official Take and up to four earlier ones. A retry uses full Takes only."""
    same = [row for row in rows if row.get("official") and row.get("spot_version") == SPOT_VERSION]
    same.sort(key=_row_stamp)
    current = next((row for row in rows if str(row.get("take_id")) == str(take_id)), None)
    if current is None:
        from services.speaker_normal import take_created_at
        created = take_created_at(database, take_id)
        if created:
            same = [row for row in same if _row_stamp(row) < (str(created), str(take_id))]
        return same[-5:]
    if current.get("official") and current.get("spot_version") == SPOT_VERSION:
        earlier = [row for row in same if _row_stamp(row) < _row_stamp(current)]
        return earlier[-4:] + [current]
    earlier = [row for row in same if _row_stamp(row) < _row_stamp(current)]
    return earlier[-5:]


def _pooled(database: Any, user_id: str, measure: str, take_id: str, leave_out: Any) -> list:
    from services.speaker_normal import spot_rows

    rows = [row for row in spot_rows(database, user_id) if isinstance(row, dict)]
    values: list = []
    for row in _spot_window(database, rows, take_id):
        values.extend(_spot_values(row, measure, _excluded(row, take_id, leave_out)))
    return values


def _before_word(database: Any, user_id: str, take_id: str, leave_out: Any) -> dict | None:
    from services.speaker_normal import spot_rows

    shares = []
    rows = [row for row in spot_rows(database, user_id) if isinstance(row, dict)]
    for row in _spot_window(database, rows, take_id):
        _rate, share = _filler_figures(row, _excluded(row, take_id, leave_out))
        if share is not None:
            shares.append(share)
    # A share is between 0 and 1. The filler-rate scale is per hundred words
    # and would hide a rare filler. The floor is half of 0.1, not a tuned cutoff.
    return _summarise(shares, 0.1)


def usual(database: Any, user_id: str, measure: str, *, take_id: str, leave_out: Any = None) -> dict | None:
    """This speaker's middle and usual spread for one measure, or None.

    Private (AC-9). Spot measures use this Take and up to four earlier official
    Takes of the same list version. A gap uses only its own kind. Voice
    measures use the reference from before this Take when it is ready, and
    otherwise this Take's own unflagged clips. Fewer than five samples is None.
    """
    key = _cue_key(measure)
    if key is not None:
        return _voice_summary(database, user_id, key, str(take_id))
    if measure not in SPOT_SCALES:
        return None
    summary = _summarise(_pooled(database, user_id, measure, str(take_id), leave_out), SPOT_SCALES[measure])
    if summary is None or measure != "filler_rate":
        return summary
    before = _before_word(database, user_id, str(take_id), leave_out)
    if before is not None:
        summary = {**summary, "before_word": before}
    return summary


def percentile(database: Any, user_id: str, measure: str, value: Any, *,
               take_id: str, leave_out: Any = None) -> float | None:
    """Where ``value`` sits in this speaker's samples, from 0 to 1, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    key = _cue_key(measure)
    if key is not None:
        summary = _voice_summary(database, user_id, key, str(take_id))
        if summary is None:
            return None
        slot = _voice_slot(baseline_before(database, user_id, str(take_id)), key)
        if slot is not None:
            from statistics import NormalDist
            rank = NormalDist(summary["middle"], summary["spread"]).cdf(float(value))
            return min(1.0, max(0.0, rank))
        samples = _numbers(_own_clip_values(database, str(take_id), key))
        return None if len(samples) < MIN_SAMPLES else _rank(samples, float(value))
    if measure not in SPOT_SCALES:
        return None
    samples = _numbers(_pooled(database, user_id, measure, str(take_id), leave_out))
    if len(samples) < MIN_SAMPLES:
        return None
    return _rank(samples, float(value))


def _candidate_cues(pick: dict, label: str) -> dict | None:
    for item in pick.get("candidates") or []:
        if isinstance(item, dict) and item.get("label") == label and isinstance(item.get("cues"), dict):
            return item["cues"]
    return None


def _automatic_target(database: Any, pick: dict | None) -> dict | None:
    from services.speaker_normal import agreement_holds, automatic_steady

    if not isinstance(pick, dict) or not automatic_steady() or not agreement_holds(database):
        return None
    return _candidate_cues(pick, str(pick.get("steadier") or ""))


def _scale_from_baseline(record: dict | None) -> tuple[dict, dict]:
    means: dict[str, float] = {}
    spread: dict[str, float] = {}
    if not isinstance(record, dict):
        return means, spread
    for key in TREMBLE_CUES:
        slot = _voice_slot(record, key)
        if slot is None:
            continue
        means[key] = float(slot["mean"])
        spread[key] = _spread_of(slot, key)
    return means, spread


def _scale_from_clips(database: Any, take_id: str, excluded=None) -> tuple[dict, dict]:
    from services.moment_picker_vv import SCALES

    means: dict[str, float] = {}
    spread: dict[str, float] = {}
    for key in TREMBLE_CUES:
        summary = _summarise(_own_clip_values(database, take_id, key, excluded), SCALES.get(key, 1.0))
        if summary is None:
            continue
        means[key] = summary["middle"]
        spread[key] = summary["spread"]
    return means, spread


def _without_skipped_samples(database, user_id, take_id, record):
    if not record or getattr(database, "client", None) is None:
        return record
    offset = 0
    while True:
        rows = (database.client.table("ai_page_excluded_samples").select("take_id,sample,ord")
                .eq("user_id", user_id).neq("take_id", take_id).order("take_id").order("ord")
                .range(offset, offset + 499).execute().data or [])
        record = fold_contribution(record, {"samples": [r["sample"] for r in rows]}, -1)
        if len(rows) < 500:
            return record
        offset += len(rows)


def tremble_reference(database: Any, user_id: str, take_id: str) -> dict | None:
    """The tremble check's target and the voice reference's spread (N780).

    A reviewed moment is the target. Neither, no pick, or automatic mode off
    uses the voice reference. Private (AC-9).
    """
    record = baseline_before(database, user_id, str(take_id))
    record = _without_skipped_samples(database, user_id, str(take_id), record)
    means, spread = _scale_from_baseline(record)
    if not spread:
        from services.ai_page import skipped_ids
        excluded = skipped_ids(database, str(take_id)) if getattr(database, "client", None) is not None else set()
        means, spread = _scale_from_clips(database, str(take_id), excluded)
    if not spread:
        return None
    from services.speaker_normal import steady_row

    pick = steady_row(database, str(take_id))
    answer = pick.get("answer") if isinstance(pick, dict) else None
    chosen = _candidate_cues(pick, answer) if answer in ("a", "b") and isinstance(pick, dict) else None
    if answer != "neither":
        chosen = chosen or _automatic_target(database, pick if isinstance(pick, dict) else None)
    target_cues = chosen if chosen is not None else means
    source = "steady" if chosen is not None else "baseline"
    target = {key: float(target_cues[key]) for key in TREMBLE_CUES
              if key in spread and isinstance(target_cues.get(key), (int, float))
              and not isinstance(target_cues.get(key), bool)}
    if not target:
        return None
    return {"target": target, "spread": {key: spread[key] for key in target}, "source": source}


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

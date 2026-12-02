"""Versioned microphone features shared with the developer preview (N743)."""
from __future__ import annotations

import logging
import math
from statistics import mean, pstdev

import httpx
import numpy as np
from postgrest.exceptions import APIError

VERSION = "mic-1"
RATE = 12_000
WINDOW_SECONDS = 3
FRAME = RATE // 50
MIN_WINDOWS = 2
MIN_RECORDINGS = 3
TOLERANCE_STEPS = {"sniper": 0.6, "pause": 0.08, "pitch": 1.0, "loudness": 3.0}
log = logging.getLogger(__name__)


def _pitch(samples: np.ndarray) -> float | None:
    # A 40 ms frame, lags covering 75 to 500 Hz. Use the first strong
    # local maximum to avoid selecting a subharmonic instead of the voice.
    low, high = RATE // 500, RATE // 75
    length = len(samples) - high - 1
    lags = np.arange(low - 1, high + 2)
    window = np.lib.stride_tricks.sliding_window_view(samples, length)[lags]
    reference = samples[:length]
    norm = np.sqrt(np.sum(window * window, axis=1) * np.sum(reference * reference))
    corr = np.zeros(len(lags))
    np.divide(np.sum(window * reference, axis=1), norm, out=corr, where=norm > 0)
    strong = max(0.7, float(corr.max()) * 0.92)
    indices = np.flatnonzero((corr[1:-1] >= strong) & (corr[1:-1] >= corr[:-2]) & (corr[1:-1] >= corr[2:]))
    return 12 * math.log2(RATE / (low + int(indices[0])) / 100) if len(indices) else None


def _peaks(levels: list[float], voiced: list[bool]) -> int:
    smooth = [mean(levels[max(0, i - 1):i + 2]) for i in range(len(levels))]
    count, previous = 0, -6
    for i in range(1, len(smooth) - 1):
        value = smooth[i]
        if (voiced[i] and i - previous >= 6 and smooth[i - 1] < value >= smooth[i + 1]
                and value - min(smooth[max(0, i - 6):i]) >= 3
                and value - min(smooth[i + 1:i + 7]) >= 3):
            count += 1
            previous = i
    return count


def measure_window(pcm: np.ndarray, sample_rate: int) -> dict[str, float]:
    """Measure one 3 s window of mono PCM, using the browser's units."""
    if len(pcm) != sample_rate * WINDOW_SECONDS:
        return {}
    pos = np.arange(RATE * WINDOW_SECONDS) * sample_rate / RATE
    left = pos.astype(np.int64)
    mix = pos - left
    samples = pcm[left] * (1 - mix) + pcm[np.minimum(left + 1, len(pcm) - 1)] * mix
    levels = (20 * np.log10(np.sqrt(np.mean(samples.reshape(-1, FRAME) ** 2, axis=1)) + 1e-9)).tolist()
    peak = max(levels)
    if peak < -58:
        return {}
    voiced = [level >= max(-58, peak - 26) for level in levels]
    valid = [i for i, flag in enumerate(voiced) if flag]
    if len(valid) < 40 or valid[-1] - valid[0] + 1 < 90:
        return {}
    first, end = valid[0], valid[-1] + 1
    window_db = [levels[i] for i in valid]
    pause_frames = sum(len(run) for run in _pauses(voiced[first:end]) if len(run) >= 10)
    values = {"pause": pause_frames / (end - first),
              "loudness": mean(window_db[-max(2, len(window_db) // 5):]) - mean(window_db)}
    peaks = _peaks(levels[first:end], voiced[first:end])
    if peaks >= 2:
        values["sniper"] = peaks * 50 / (end - first)
    pitches = []
    for i in range(0, len(voiced) - 1, 5):
        if voiced[i] and voiced[i + 1]:
            pitch = _pitch(samples[i * FRAME:(i + 2) * FRAME])
            if pitch is not None:
                pitches.append(pitch)
    if len(pitches) >= 8:
        values["pitch"] = pstdev(pitches)
    return values


def _pauses(voiced: list[bool]):
    from itertools import groupby

    return (list(run) for flag, run in groupby(voiced) if not flag)


def summarize_recording(pcm: np.ndarray, sample_rate: int) -> dict[str, list[float]]:
    """Keep window measures only, capped at 30 seconds per saved note."""
    size = sample_rate * WINDOW_SECONDS
    result: dict[str, list[float]] = {}
    for start in range(0, min(len(pcm), size * 10) - size + 1, size):
        for cue, value in measure_window(pcm[start:start + size], sample_rate).items():
            result.setdefault(cue, []).append(round(value, 4))
    return result


def targets_for_review(database, user: str, granted_at: str) -> dict[str, dict[str, float]]:
    """Derive a bounded guide from currently retained, opted-in voice notes."""
    from services.chats import _rows, _table

    try:
        rows = _rows(_table(database, "lounge_voice_replies")
                     .select("sha256,feedback:analysis->metrics->mic_feedback,lounge_messages!inner()")
                     .eq("lounge_messages.user_id", user).eq("lounge_messages.chat_erased", False)
                     .gte("lounge_messages.created_at", granted_at)
                     .eq("analysis->metrics->mic_feedback->>version", VERSION)
                     .order("created_at", desc=True).limit(24))
    except (APIError, httpx.HTTPError, OSError) as error:
        log.warning("Compatible voice reference unavailable: %s", type(error).__name__)
        return {}
    return _targets(rows)


def _targets(rows: list[dict]) -> dict[str, dict[str, float]]:
    measures: dict[str, list[float]] = {axis: [] for axis in TOLERANCE_STEPS}
    seen: set[str] = set()
    for row in rows:
        digest = row.get("sha256")
        feedback = row.get("feedback")
        if not isinstance(digest, str) or digest in seen or not isinstance(feedback, dict) or feedback.get("version") != VERSION:
            continue
        windows = feedback.get("windows")
        if not isinstance(windows, dict):
            continue
        seen.add(digest)
        for axis, notes in measures.items():
            values = windows.get(axis)
            if isinstance(values, list) and MIN_WINDOWS <= len(values) <= 10 and all(
                isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in values
            ):
                notes.append(mean(values))
    return {
        axis: {"reference": round(mean(notes), 3),
               "tolerance": round(max(step / 2, min(pstdev(notes), step * 3)), 3)}
        for axis, step in TOLERANCE_STEPS.items()
        if len(notes := measures[axis]) >= MIN_RECORDINGS
    }

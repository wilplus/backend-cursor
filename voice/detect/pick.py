"""Detectors. An unclear margin is never an error."""

from __future__ import annotations

from voice.settings import load


def word_stress(syllables: list[dict], expected_index: int) -> dict | None:
    if len(syllables) < 3:
        return None
    ranked = sorted(syllables, key=lambda row: row["prominence"], reverse=True)
    margin = ranked[0]["prominence"] - ranked[1]["prominence"]
    if margin < float(load()["thresholds"]["stress_margin"]):
        return None
    heard = syllables.index(ranked[0])
    if heard == expected_index:
        return None
    return {
        "pattern": "word_stress",
        "heard": heard,
        "expected": expected_index,
        "confidence": margin,
    }


def final_fall(points: list[dict], statement: bool) -> dict | None:
    """A statement must end at least 3 semitones below the speaker's median (content/l1/polish.json)."""
    if not statement or len(points) < 2:
        return None
    end = end_semitones(points)
    need = float(load()["thresholds"]["final_fall_semitones"])
    if end is None or end <= -need:
        return None
    return {"pattern": "final_fall", "confidence": end + need}


def end_semitones(points: list[dict]) -> float | None:
    """The median pitch of the last 150 ms of voice, skipping the last 30 ms (creak)."""
    cfg = load()["thresholds"]
    last = float(points[-1]["time"])
    start = last - (float(cfg["final_fall_end_ms"]) + float(cfg["final_fall_skip_ms"])) / 1000
    stop = last - float(cfg["final_fall_skip_ms"]) / 1000
    window = sorted(float(p["semitones"]) for p in points if start <= float(p["time"]) <= stop)
    if not window:
        return None
    return window[len(window) // 2]


def pick_one(found: list[dict], priorities: dict[str, float]) -> dict | None:
    if not found:
        return None

    def score(row: dict) -> float:
        return float(priorities.get(row["pattern"], 0)) * float(
            row.get("confidence") or 0
        )

    return max(found, key=score)

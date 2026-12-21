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
    if not statement or len(points) < 2:
        return None
    drop = points[0]["semitones"] - points[-1]["semitones"]
    need = float(load()["thresholds"]["final_fall_semitones"])
    if drop >= need:
        return None
    return {"pattern": "final_fall", "confidence": max(0.0, need - drop)}


def pick_one(found: list[dict], priorities: dict[str, float]) -> dict | None:
    if not found:
        return None

    def score(row: dict) -> float:
        return float(priorities.get(row["pattern"], 0)) * float(
            row.get("confidence") or 0
        )

    return max(found, key=score)

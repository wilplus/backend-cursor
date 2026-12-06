"""Compare one fast clip with and without a stored baseline.

Goal: show whether the speaker's own usual changes the suggestion. The suites
are synthetic, the same shape as the moment-picker unit test. No recorded
warm-up audio is in the repo.
"""
from __future__ import annotations

from typing import Any


def _suite(pace: float, pauses: float, pitch_range: float = 4.0) -> dict:
    """One VV suite. Goal: pace and pause, enough for a signature."""
    return {
        "vocal": {
            "articulation_rate_wpm": pace,
            "speech_rate_wpm": pace * 0.8,
            "pause_share": pauses,
            "pitch_range_st": pitch_range,
        },
        "verbal": {"hedges_per_100": 1.0},
    }


def compare() -> dict[str, Any]:
    """Read the same clip three ways. Goal: a slow usual calls it rushing, a fast usual does not."""
    from services.moment_picker_vv import for_recording

    moment = {"fast": _suite(215, 0.01, pitch_range=2.0)}
    library = [
        {"session_id": f"lib{n}", "role": "error", "pattern": "Other",
         "clips": [{"vv": _suite(148 + n, 0.11)}]}
        for n in range(7)
    ]
    pair = [
        {"session_id": "e1", "role": "error", "pattern": "Rushing",
         "clips": [{"vv": _suite(210, 0.02, pitch_range=2.5)}]},
        {"session_id": "c1", "role": "correct", "pair_of": "e1", "pattern": "Rushing",
         "clips": [{"vv": _suite(150, 0.15, pitch_range=5.0)}]},
    ]
    recordings = [*library, *pair]

    def baseline(pace: float) -> dict:
        cues = {
            "speech_rate_wpm": {"mean": pace * 0.8, "sd": 1.0, "n": 8, "m2": 8.0},
            "articulation_rate_wpm": {"mean": pace, "sd": 1.0, "n": 8, "m2": 8.0},
            "pause_share": {"mean": 0.01 if pace >= 200 else 0.12, "sd": 0.01, "n": 8, "m2": 0.01},
        }
        return {"speech_seconds": 70.0, "cues": cues}

    def name(report: dict) -> str | None:
        return (report.get("suggestions") or {}).get("fast", {}).get("pattern")

    without = for_recording(moment, recordings)
    slow = for_recording(moment, recordings, baseline(150))
    fast = for_recording(moment, recordings, baseline(215))
    ok = (
        without.get("normalisation") == "library"
        and name(without) == "Rushing"
        and slow.get("baseline") is True
        and name(slow) == "Rushing"
        and name(fast) != "Rushing"
    )
    return {
        "fixtures": "synthetic VV suites; no recorded audio",
        "pass": ok,
        "without_baseline": {"normalisation": without.get("normalisation"), "pattern": name(without)},
        "baseline_slow_usual": {"baseline": slow.get("baseline"), "pattern": name(slow)},
        "baseline_fast_usual": {"baseline": fast.get("baseline"), "pattern": name(fast)},
        "reason": "A fast clip is rushing against a slow usual, and not against a fast usual." if ok
        else "The stored baseline did not change the suggestion.",
    }

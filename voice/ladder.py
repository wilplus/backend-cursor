"""Find one accent pattern in a take. An unclear take names no pattern."""

from __future__ import annotations

from voice.detect.pick import final_fall
from voice.measure.signal import measure_wav


def pattern_in(wav_path: str, statement: bool = True) -> str | None:
    measured = measure_wav(wav_path)
    found = final_fall(measured.get("points") or [], statement)
    if not found:
        return None
    return str(found["pattern"])

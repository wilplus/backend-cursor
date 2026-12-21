"""Find one accent pattern in a take. An unclear take names no pattern."""

from __future__ import annotations

from voice.detect.pick import final_fall


def pattern_in(measured: dict, statement: bool = True) -> str | None:
    found = final_fall(measured.get("points") or [], statement)
    if not found:
        return None
    return str(found["pattern"])


def last_word(text: str) -> str:
    words = [word.strip(".,!?;:\"'") for word in text.split()]
    words = [word for word in words if word]
    return words[-1] if words else ""

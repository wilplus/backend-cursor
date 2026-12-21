"""Read the founder content files. Only approved sentences are shown."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "content"


def _read(name: str) -> dict:
    return json.loads((ROOT / name).read_text())


def ui_copy() -> dict:
    return _read("ui_copy.json")


def consent() -> dict:
    return _read("consent.json")


def approved_sentences() -> list[dict]:
    rows = _read("sentences.json").get("sentences") or []
    return [row for row in rows if row.get("status") == "approved" and row.get("text")]


def approved_enrollment() -> list[dict]:
    data = _read("enrollment.json")
    if data.get("status") != "approved":
        return []
    return [
        row for row in data.get("sentences") or [] if row.get("status") == "approved"
    ]


def tip_text(pattern: str, level: int) -> str | None:
    data = _read("tips.json")
    if data.get("status") != "approved":
        return None
    text = (data.get(pattern) or {}).get(str(level))
    if not isinstance(text, str) or text.startswith("TODO"):
        return None
    return text

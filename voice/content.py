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
    return [
        row
        for row in rows
        if row.get("status") == "approved" and row.get("text") and not row.get("probe")
    ]


def approved_enrollment() -> list[dict]:
    data = _read("enrollment.json")
    if data.get("status") != "approved":
        return []
    rows = []
    for index, row in enumerate(data.get("sentences") or [], start=1):
        if isinstance(row, str) and row.strip():
            rows.append({"id": f"en_{index:02d}", "text": row, "status": "approved"})
        elif isinstance(row, dict) and row.get("status") == "approved" and row.get("text"):
            rows.append(row)
    return rows


def tip_text(pattern: str, level: int) -> str | None:
    data = _read("tips.json")
    if data.get("status") != "approved":
        return None
    nested = data.get("tips")
    tips = nested if isinstance(nested, dict) else data
    text = (tips.get(pattern) or {}).get(str(level))
    if not isinstance(text, str) or text.startswith("TODO"):
        return None
    return text

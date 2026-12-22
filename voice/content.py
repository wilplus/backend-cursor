"""Read the founder content files. Draft words are shown to the allowlist only."""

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


def _visible(status: str | None, include_draft: bool) -> bool:
    if status == "approved":
        return True
    return include_draft and status == "draft"


def approved_sentences() -> list[dict]:
    return practice_sentences(include_draft=False)


def practice_sentences(include_draft: bool = False) -> list[dict]:
    rows = _read("sentences.json").get("sentences") or []
    return [
        row
        for row in rows
        if _visible(row.get("status"), include_draft) and row.get("text") and not row.get("probe")
    ]


def approved_enrollment() -> list[dict]:
    return enrollment_lines(include_draft=False)


def enrollment_lines(include_draft: bool = False) -> list[dict]:
    data = _read("enrollment.json")
    if not _visible(data.get("status"), include_draft):
        return []
    rows = []
    for index, row in enumerate(data.get("sentences") or [], start=1):
        if isinstance(row, str) and row.strip():
            rows.append({"id": f"en_{index:02d}", "text": row, "status": data.get("status")})
        elif isinstance(row, dict) and _visible(row.get("status"), include_draft) and row.get("text"):
            rows.append(row)
    return rows


def sentence_text(sentence_id: str) -> str:
    for row in practice_sentences(include_draft=True) + enrollment_lines(include_draft=True):
        if row.get("id") == sentence_id:
            return str(row["text"])
    return ""


def tip_text(pattern: str, level: int, include_draft: bool = False) -> str | None:
    data = _read("tips.json")
    if not _visible(data.get("status"), include_draft):
        return None
    nested = data.get("tips")
    tips = nested if isinstance(nested, dict) else data
    return _usable((tips.get(pattern) or {}).get(str(level)))


def say_text(key: str, include_draft: bool = False) -> str | None:
    """The coach's other lines: sounds right, fixed, move on, next sentence."""
    data = _read("tips.json")
    if not _visible(data.get("status"), include_draft):
        return None
    return _usable((data.get("other") or {}).get(key))


def _usable(text: object) -> str | None:
    if not isinstance(text, str) or text.startswith("TODO"):
        return None
    return text

"""Read-only, owner-scoped Sunday note history for earlier app versions."""
from __future__ import annotations

from typing import Any, Optional


def _rows_of(database: Any, user_id: str, note_id: str) -> list[dict]:
    """The note's rows in the thread, oldest first."""
    rows = database.get_lounge_messages_page(str(user_id), limit=300) or []
    return [r for r in reversed(rows)
            if (r.get("metadata") or {}).get("sunday_note_id") == str(note_id)]


def state(database: Any, user_id: str, note_id: str) -> Optional[dict]:
    """Only previously written notes are visible. Never re-open a prompt."""
    note = database.get_sunday_note(user_id, note_id)
    if not note or note.get("status") != "written":
        return None
    rows = _rows_of(database, user_id, note_id)
    case = next((r for r in rows if (r.get("metadata") or {}).get("sunday_step") == "case"), {})
    likely = (case.get("metadata") or {}).get("likely") or []
    kind = "sales" if (case.get("metadata") or {}).get("kind") == "sales" else "self"
    return {"id": str(note["id"]), "case": note.get("body") or "", "likely": likely, "kind": kind,
            "new_principle": note.get("new_principle"), "step": "closed",
            "rows": [{"role": r["role"], "body": r["body"],
                      "step": (r.get("metadata") or {}).get("sunday_step")}
                     for r in rows if (r.get("metadata") or {}).get("sunday_step")
                     not in ("head", "case")]}

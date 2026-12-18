"""A student belongs to one tutor (N827 step 2).

The founder is the first tutor. An invite link carries the tutor when its
owner is a tutor: the person who joins is that tutor's student, and a later
link does not move them. A tutor sees only those students. The founder still
sees every account.
"""
from __future__ import annotations

from typing import Any, Optional

from services.chats import _rows, _table, _UNIQUE_VIOLATION

TUTORS = "tutors"
STUDENTS = "tutor_students"


def is_tutor(database: Any, user_id: Any) -> bool:
    rows = _rows(_table(database, TUTORS).select("user_id")
                 .eq("user_id", str(user_id)).limit(1))
    return bool(rows)


def student_ids(database: Any, tutor_id: Any) -> set[str]:
    rows = _rows(_table(database, STUDENTS).select("student_id")
                 .eq("tutor_id", str(tutor_id)))
    return {str(row["student_id"]) for row in rows if row.get("student_id")}


def claim(database: Any, tutor_id: Any, student_id: Any) -> Optional[str]:
    """Record the student under this tutor, if the owner is a tutor and the
    student has none yet. Returns the tutor they belong to, or None."""
    tutor_id, student_id = str(tutor_id), str(student_id)
    if tutor_id == student_id or not is_tutor(database, tutor_id):
        return _tutor_of(database, student_id)
    if _tutor_of(database, student_id):
        return _tutor_of(database, student_id)
    try:
        _rows(_table(database, STUDENTS).insert({
            "student_id": student_id, "tutor_id": tutor_id}))
    except Exception as exc:
        if _UNIQUE_VIOLATION not in str(exc):
            raise
    return _tutor_of(database, student_id)


def _tutor_of(database: Any, student_id: str) -> Optional[str]:
    rows = _rows(_table(database, STUDENTS).select("tutor_id")
                 .eq("student_id", student_id).limit(1))
    return str(rows[0]["tutor_id"]) if rows else None

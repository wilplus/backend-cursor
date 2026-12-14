"""Owner-scoped settings and privacy operations for saved Life Panel copy.

Retain the original table and field names so older records remain accessible
after the Principles generator is retired.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger(__name__)

_USER_COPY_TABLE = "life_user_copy"
_USER_COPY_FIELDS = ("mantra_title", "mantra_question",
                     "distraction_question")
_USER_COPY_MAX_LEN = 300


def _copy_table():
    from services.db import db
    return db.client.table(_USER_COPY_TABLE)


def _copy_rows(result: Any) -> list[dict]:
    data = getattr(result, "data", None)
    return list(data) if isinstance(data, list) else []


def get_user_copy(user_id: str) -> dict:
    """This user's overrides. Every field present, NULL when unset — the FE
    falls back to the founder defaults on NULL. Never raises."""
    try:
        rows = _copy_rows(_copy_table().select("*")
                          .eq("user_id", user_id).limit(1).execute())
        row = rows[0] if rows else {}
    except Exception as e:
        logger.warning("life: get_user_copy failed user=%s: %s", user_id, e)
        row = {}
    return {field: row.get(field) or None for field in _USER_COPY_FIELDS}


def sanitize_user_copy(body: Any) -> dict:
    """The PUT contract: only the three known fields; trimmed and capped;
    blank or non-string ⇒ NULL, which MEANS "back to the founder's line"."""
    if not isinstance(body, dict):
        return {}
    out: dict[str, Any] = {}
    for field in _USER_COPY_FIELDS:
        if field not in body:
            continue
        value = body.get(field)
        text = value.strip()[:_USER_COPY_MAX_LEN] \
            if isinstance(value, str) else ""
        out[field] = text or None
    return out


def upsert_user_copy(user_id: str, fields: dict) -> Optional[dict]:
    """Write the user's own wording. Returns the effective overrides."""
    clean = sanitize_user_copy(fields)
    if not clean:
        return get_user_copy(user_id)
    try:
        _copy_table().upsert({
            "user_id": user_id,
            **clean,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }, on_conflict="user_id").execute()
    except Exception as e:
        logger.error("life: upsert_user_copy failed user=%s: %s", user_id, e)
        return None
    return get_user_copy(user_id)


def delete_user_copy(user_id: str) -> Optional[int]:
    """Hard-delete path (BE-10). Count, or None so the route can report."""
    try:
        res = _copy_table().delete().eq("user_id", user_id).execute()
        return len(_copy_rows(res))
    except Exception as e:
        logger.error("life: delete_user_copy failed user=%s: %s", user_id, e)
        return None


def export_user_copy(user_id: str) -> Optional[list[dict]]:
    """The raw rows for the panel export. None on failure so the export can
    report itself incomplete."""
    try:
        return _copy_rows(_copy_table().select("*")
                          .eq("user_id", user_id).limit(10).execute())
    except Exception as e:
        logger.warning("life: export_user_copy failed user=%s: %s",
                       user_id, e)
        return None

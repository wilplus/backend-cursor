"""Owner-scoped access to historical Life Panel setup documents.

Listings exclude the document text. Export includes the original text, and
deletion reports failures so they cannot be mistaken for an empty archive.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

_SETUP_DOCUMENTS_TABLE = "life_setup_documents"


def _doc_table():
    from services.db import db
    return db.client.table(_SETUP_DOCUMENTS_TABLE)


def _doc_rows(result: Any) -> list[dict]:
    data = getattr(result, "data", None)
    return list(data) if isinstance(data, list) else []


def list_setup_documents(user_id: str, *, limit: int = 20) -> list[dict]:
    """Metadata only, latest first. extracted_text never rides a listing."""
    try:
        res = (_doc_table()
               .select("id, file_name, mime_type, char_count, status, "
                       "created_at")
               .eq("user_id", user_id)
               .order("created_at", desc=True)
               .limit(max(1, min(100, limit))).execute())
        return _doc_rows(res)
    except Exception as e:
        logger.warning("life: list_setup_documents failed user=%s: %s",
                       user_id, e)
        return []


def get_setup_document(user_id: str,
                       document_id: Optional[str] = None) -> Optional[dict]:
    """One document WITH its text — the newest processed one when no id is
    given. Owner-scoped like every life read."""
    try:
        query = _doc_table().select("*").eq("user_id", user_id)
        if document_id:
            query = query.eq("id", document_id)
        else:
            query = query.eq("status", "processed")
        rows = _doc_rows(query.order("created_at", desc=True)
                         .limit(1).execute())
        return rows[0] if rows else None
    except Exception as e:
        logger.warning("life: get_setup_document failed user=%s: %s",
                       user_id, e)
        return None


def delete_setup_documents(user_id: str) -> Optional[int]:
    """Hard-delete path (BE-10). Returns the removed count, or None on
    failure — the route reports a partial delete rather than claiming
    success."""
    try:
        res = _doc_table().delete().eq("user_id", user_id).execute()
        return len(_doc_rows(res))
    except Exception as e:
        logger.error("life: delete_setup_documents failed user=%s: %s",
                     user_id, e)
        return None


def export_setup_documents(user_id: str) -> Optional[list[dict]]:
    """Everything, INCLUDING extracted_text — an export exists so the user
    can leave with all of it. None on failure so the export can say so."""
    try:
        res = (_doc_table().select("*").eq("user_id", user_id)
               .limit(1000).execute())
        return _doc_rows(res)
    except Exception as e:
        logger.warning("life: export_setup_documents failed user=%s: %s",
                       user_id, e)
        return None

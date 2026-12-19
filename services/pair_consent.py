"""Training-yes reads used when a speaker turns training off."""
from __future__ import annotations

import logging
from typing import Any, Optional

_log = logging.getLogger(__name__)


def principal_for_user(database: Any, owner_user_id: Any) -> Optional[str]:
    if not owner_user_id:
        return None
    reader = getattr(database, "get_owner_principal_for_user", None)
    if reader is None:
        return None
    try:
        row = reader(str(owner_user_id))
    except Exception as e:  # noqa: BLE001
        _log.info("owner principal lookup failed: %s", e, exc_info=True)
        return None
    return str(row["id"]) if isinstance(row, dict) and row.get("id") else None


def consent_for_principal(database: Any, principal_id: Optional[str]) -> dict:
    if not principal_id:
        return {"active": False}
    reader = getattr(database, "get_mlc2_training_consent_status", None)
    if reader is None:
        return {"active": False}
    try:
        status = reader(principal_id) or {}
    except Exception as e:  # noqa: BLE001
        _log.info("training consent status read failed: %s", e, exc_info=True)
        return {"active": False}
    return status if isinstance(status, dict) else {"active": False}


def holds_training_yes(database: Any, principal_id: Optional[str]) -> bool:
    if not principal_id:
        return False
    if consent_for_principal(database, principal_id).get("active") is not True:
        return False
    from services.account_deletion import learning_stopped

    return not learning_stopped(database, principal_id)


def erase_withdrawn_sheets(database: Any, principal_id: Any) -> dict:
    """Delete coach sheets about this person's Takes after a withdrawal."""
    if not principal_id:
        return {"skipped": "no principal"}
    if holds_training_yes(database, str(principal_id)):
        return {"skipped": "holds the training yes"}
    reader = getattr(database, "take_ids_for_principal", None)
    eraser = getattr(database, "delete_learning_sheets_for_takes", None)
    if reader is None or eraser is None:
        return {"unavailable": "no sheet erasure on this database"}
    try:
        takes = reader(str(principal_id))
        deleted = eraser(takes) if takes else {}
    except Exception as e:  # noqa: BLE001
        _log.warning("withdrawn sheet erasure failed: %s", e, exc_info=True)
        return {"unavailable": str(e)[:200]}
    return {"takes": len(takes), "deleted": dict(deleted or {})}

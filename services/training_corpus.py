"""Erase training copies after a speaker turns training off."""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def enqueue_corpus_purge(acquisition_principal_id: Any) -> bool:
    """Erase due copies now. Never raises."""
    if not acquisition_principal_id:
        return False
    try:
        result = purge_due_copies(str(acquisition_principal_id))
        return int(result.get("failed") or 0) == 0
    except Exception as error:  # noqa: BLE001
        logger.warning("training corpus purge failed principal=%s: %s",
                       acquisition_principal_id, error, exc_info=True)
        return False


def purge_due_copies(acquisition_principal_id: str, *,
                     database: Any = None) -> dict:
    if database is None:
        from services.db import db as database
    from services.pair_consent import erase_withdrawn_sheets

    erase_withdrawn_sheets(database, str(acquisition_principal_id))
    due = database.list_due_training_corpus_items(str(acquisition_principal_id))
    erased = failed = 0
    for item in due or []:
        if item.get("storage_key") and item.get("state") != "purged" \
                and not _object_gone(item):
            failed += 1
            continue
        if database.erase_training_corpus_item(str(item["id"])):
            erased += 1
        else:
            failed += 1
    return {"erased": erased, "failed": failed}


def _object_gone(item: dict) -> bool:
    try:
        from services.lab_audio_storage import delete_verified_lab_audio_object

        return bool(delete_verified_lab_audio_object(
            str(item["storage_key"]), bucket=str(item.get("bucket") or ""),
            storage_provider=str(item.get("storage_provider") or ""),
            expected_sha256=str(item.get("object_sha256") or "")))
    except Exception as error:  # noqa: BLE001
        logger.warning("training corpus object not erased item=%s: %s",
                       item.get("id"), error, exc_info=True)
        return False

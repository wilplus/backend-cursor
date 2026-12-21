"""Delete stored objects of voided pair releases."""
from __future__ import annotations

import logging
from typing import Any

_log = logging.getLogger(__name__)


def sweep_voided(database: Any, storage: Any) -> dict:
    lister = getattr(database, "list_voided_unpurged_pair_releases", None)
    if lister is None:
        return {"purged": 0, "unavailable": "no release ledger on this database"}
    try:
        due = lister() or []
    except Exception as e:  # noqa: BLE001
        _log.warning("voided release read failed: %s", e, exc_info=True)
        return {"purged": 0, "unavailable": str(e)[:200]}
    purged = 0
    failed: list[str] = []
    for release in due:
        if not isinstance(release, dict):
            continue
        rid = str(release.get("id") or "")
        bucket = str(release.get("storage_bucket") or "")
        key = str(release.get("storage_key") or "")
        try:
            storage.delete(bucket, key)
            storage.delete(bucket, key.replace("pairs.jsonl", "manifest.json"))
            database.mark_pair_release_purged(rid)
            purged += 1
        except Exception as e:  # noqa: BLE001
            _log.warning("voided release %s not purged: %s", rid, e, exc_info=True)
            failed.append(rid)
    return {"purged": purged, "failed": failed}


class R2ReleaseStorage:
    def __init__(self, config: Any):
        self._config = config
        self._client = None

    def client(self) -> Any:
        if self._client is None:
            from services.r2_client import build_r2_client
            self._client = build_r2_client(self._config)
        return self._client

    def delete(self, bucket: str, key: str) -> None:
        self.client().delete_object(Bucket=bucket, Key=key)

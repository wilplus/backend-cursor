"""Take repository — the F1 v2_sessions (Takes) table access carved out of services/db.py
(audit Q-A1 step 2 / Q-A2, Phase 4, 2026-09-14).

Every method here is the verbatim body it had on DatabaseService; db.py keeps
a one-line delegate under the same name, so the ~360 test sites that patch
``db.<method>`` and every caller keep working unchanged. The repository takes
the injected database service (the feedback_repository idiom) and reads the
Supabase client THROUGH it on every call (``self.client`` is a property), so
``DatabaseService.reset_connections()`` — the post-fork rebuild — is seen here
too. Nothing in this module constructs a client; only services/db.py does.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone  # noqa: F401 — used by the moved bodies
from typing import Any, Dict, List, Optional  # noqa: F401

import sentry_sdk  # noqa: F401

from services.table_repository import TableRepository

logger = logging.getLogger(__name__)



class TakeHasLineageError(Exception):
    """A Take still has ON DELETE RESTRICT dependents; the delete was refused
    and nothing was changed."""

    def __init__(self, session_ids: List[str]):
        self.session_ids = list(session_ids)
        super().__init__(f"take has lineage: {', '.join(self.session_ids)}")


class TakeDeleteNotApplied(Exception):
    """The DELETE raised nothing, but these sessions are still there."""

    def __init__(self, session_ids: List[str]):
        self.session_ids = list(session_ids)
        super().__init__(f"delete not applied: {', '.join(self.session_ids)}")



class TakeRepository(TableRepository):


















    def get_project_take_for_owner(
        self, project_id: str, take_id: str, owner_principal_id: str,
    ) -> Optional[dict]:
        """Load one Take only when both canonical ownership coordinates match."""
        try:
            result = (self.client.table("v2_sessions").select("*")
                      .eq("id", str(take_id))
                      .eq("project_id", str(project_id))
                      .eq("owner_principal_id", str(owner_principal_id))
                      .limit(1).execute())
            return result.data[0] if result.data else None
        except Exception as error:
            logger.warning(
                "get_project_take_for_owner failed project=%s take=%s: %s",
                project_id, take_id, error,
            )
            return None















































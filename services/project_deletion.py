"""Project deletion requests (P1-A, founder 2026-09-25, decisions log N8;
seven-day window N48.4 Q17 A, migration 0422).

Delete creates a REQUEST. For seven days (``due_at``) the project is locked
and its owner may cancel; after that the deletion completes by itself
(services/deletion_completion.py confirms it as the system and runs the
one-project purge). An operator may still confirm one by hand (0380).
Nothing here deletes anything. The request, and each confirm, voids every
pair release holding one of the project's pairs (0456); the release sweep
then deletes those copies, and the export's eligibility decision keeps the
pairs out of any new release while the project is leaving.

Storage is ``project_deletion_requests`` (migration 0364), deliberately apart
from ``data_purge_requests`` so a project request can never be run as an
account-wide purge.

A missing table or function reads as "no request" so an unmigrated database
keeps today's behaviour; every other failure raises.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

OPEN_STATES = ("pending", "confirmed")
_COLUMNS = (
    "id,acquisition_principal_id,project_id,state,requested_at,due_at,"
    "cancelled_at,confirmed_at,completed_at"
)
_MISSING = ("42P01", "42883", "PGRST205", "PGRST202")

# RPC exception text → (public code, HTTP status). The function raises these
# names verbatim; anything else is a server fault.
_RPC_ERRORS = {
    "PROJECT_NOT_FOUND": ("PROJECT_NOT_FOUND", 404),
    "PROJECT_DELETION_NOT_PENDING": ("PROJECT_DELETION_NOT_PENDING", 409),
    "PROJECT_DELETION_ALREADY_CONFIRMED": (
        "PROJECT_DELETION_ALREADY_CONFIRMED", 409),
    "IDEMPOTENCY_CONFLICT": ("IDEMPOTENCY_CONFLICT", 409),
    "PROJECT_DELETION_IDEMPOTENCY_KEY_REQUIRED": ("INVALID_INPUT", 400),
    # The operator's confirm (P1-B, 0380).
    "PROJECT_DELETION_NOT_FOUND": ("PROJECT_DELETION_NOT_FOUND", 404),
    "PURGE_PROJECT_NOT_OWNED": ("PURGE_PROJECT_NOT_OWNED", 409),
    # The seven-day window (0422, N48.4 Q17 A): the owner cancels only
    # before it closes; the system confirms only after.
    "PROJECT_DELETION_WINDOW_CLOSED": ("PROJECT_DELETION_WINDOW_CLOSED", 409),
    "PROJECT_DELETION_WINDOW_OPEN": ("PROJECT_DELETION_WINDOW_OPEN", 409),
}


class ProjectDeletionError(Exception):
    def __init__(self, code: str, message: str, status: int):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _code(error: BaseException) -> str:
    return str(getattr(error, "code", "") or "")


def _is_missing(error: BaseException) -> bool:
    code = _code(error)
    return code in _MISSING or any(c in str(error) for c in _MISSING)


def _one(data: Any) -> dict | None:
    if isinstance(data, list):
        data = data[0] if data else None
    return data if isinstance(data, dict) and data.get("id") else None


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _at(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def cancellable(row: dict, now: Optional[datetime] = None) -> bool:
    """Pending and still inside its seven days (0422, N48.4 Q17 A). The
    database decides on the cancel itself; this tells the app whether to
    offer it."""
    ends = _at(row.get("due_at"))
    moment = now or datetime.now(timezone.utc)
    return row.get("state") == "pending" and ends is not None and moment < ends


def public_view(row: dict | None, now: Optional[datetime] = None) -> dict | None:
    """What a user or the picker sees: state and dates, never owner ids.

    ``completes_after`` is ``due_at`` under the name the account deletion
    uses: the end of the cancel window, after which the deletion completes
    by itself (0422)."""
    if not row:
        return None
    return {
        "request_id": str(row.get("id")),
        "kind": "project",
        "project_id": str(row.get("project_id")),
        "state": row.get("state"),
        "requested_at": row.get("requested_at"),
        "due_at": row.get("due_at"),
        "completes_after": row.get("due_at"),
        "cancellable": cancellable(row, now),
        "cancelled_at": row.get("cancelled_at"),
    }


class ProjectDeletionService:
    def __init__(self, database: Any) -> None:
        # None only for a database double without a client; the real
        # database always has one. Reads then see no request.
        self.client = getattr(database, "client", None)

    def _rpc(self, name: str, params: dict) -> dict:
        if self.client is None:
            raise ProjectDeletionError(
                "PROJECT_DELETION_UNAVAILABLE",
                "Project deletion is not available yet", 503,
            )
        try:
            result = self.client.rpc(name, params).execute()
        except Exception as error:
            text = str(error)
            for raised, (code, status) in _RPC_ERRORS.items():
                if raised in text:
                    raise ProjectDeletionError(code, raised, status) from error
            if _is_missing(error):
                raise ProjectDeletionError(
                    "PROJECT_DELETION_UNAVAILABLE",
                    "Project deletion is not available yet", 503,
                ) from error
            raise
        row = _one(result.data)
        if not row:
            raise RuntimeError(f"{name} returned no row")
        return row

    def request(
        self, principal_id: str, project_id: str, idempotency_key: str,
    ) -> dict:
        return self._rpc("request_project_deletion_v1", {
            "p_acquisition_principal_id": str(principal_id),
            "p_project_id": str(project_id),
            "p_idempotency_key": str(idempotency_key),
        })

    def cancel(self, principal_id: str, project_id: str) -> dict:
        return self._rpc("cancel_project_deletion_v1", {
            "p_acquisition_principal_id": str(principal_id),
            "p_project_id": str(project_id),
        })

    def start_due(self, request_id: str) -> dict:
        """The system's confirm once the seven days have passed (0422,
        N48.4 Q17 A): the same one-project purge request the operator's
        confirm makes. Deletes nothing; services/deletion_completion.py runs
        the purge."""
        return self._rpc("start_due_project_deletion_v1", {
            "p_request_id": str(request_id),
        })

    def confirm(self, request_id: str, operator_id: str) -> dict:
        """The operator's confirm (N8): creates the one-project purge request
        and ends the owner's chance to cancel. Deletes nothing; the purge
        runs only through scripts/run_phase1_data_purge.py, double-gated."""
        return self._rpc("confirm_project_deletion_v1", {
            "p_request_id": str(request_id),
            "p_operator_id": str(operator_id),
        })

    def open_for_projects(self, project_ids: Iterable[str]) -> dict[str, dict]:
        """{project_id: open request} for the given projects. Empty when the
        table is not migrated yet."""
        ids = sorted({str(p) for p in project_ids if p})
        if not ids or self.client is None:
            return {}
        try:
            rows = (
                self.client.table("project_deletion_requests")
                .select(_COLUMNS)
                .in_("project_id", ids)
                .in_("state", list(OPEN_STATES))
                .execute().data or []
            )
        except Exception as error:
            if _is_missing(error):
                return {}
            raise
        return {str(r["project_id"]): r for r in rows if r.get("project_id")}

    def open_for_project(self, project_id: str) -> dict | None:
        return self.open_for_projects([project_id]).get(str(project_id))

    def open_for_principal(self, principal_id: str) -> list[dict]:
        """This owner's open requests, newest first. Empty before the table
        exists."""
        if not principal_id or self.client is None:
            return []
        try:
            rows = (
                self.client.table("project_deletion_requests")
                .select(_COLUMNS)
                .eq("acquisition_principal_id", str(principal_id))
                .in_("state", list(OPEN_STATES))
                .execute().data or []
            )
        except Exception as error:
            if _is_missing(error):
                return []
            raise
        rows = [row for row in rows if isinstance(row, dict)]
        return sorted(rows, key=lambda row: str(row.get("requested_at") or ""),
                      reverse=True)

    def deleting_or_deleted(self, project_ids: Iterable[str]) -> set[str]:
        """Review excludes open and completed requests. Cancelled requests do not count."""
        ids = sorted(set(project_ids))
        if self.client is None:
            return set(ids)
        blocked: set[str] = set()
        states = [*OPEN_STATES, "done"]
        for start in range(0, len(ids), 100):
            chunk = ids[start:start + 100]
            try:
                result = (self.client.table("project_deletion_requests")
                          .select("project_id,state", count="exact")
                          .in_("project_id", chunk).in_("state", states).execute())
            except Exception as error:
                if _is_missing(error):
                    continue
                raise
            # A capped read cannot establish that the other projects are clear.
            if not isinstance(result.data, list) or result.count != len(result.data):
                blocked.update(chunk)
                continue
            blocked.update(str(row["project_id"]) for row in result.data if row["state"] in states)
        return blocked

    def erased_projects(self, project_ids: Iterable[str]) -> set[str]:
        """The given projects an erasure has reached: kept as a tombstone,
        or with a finished deletion request."""
        ids = sorted({str(p) for p in project_ids if _is_uuid(str(p))})
        if not ids or self.client is None:
            return set()
        erased: set[str] = set()
        for relation, columns, keep in (
            ("projects", "id,tombstoned_at",
             lambda row: bool(row.get("tombstoned_at"))),
            ("project_deletion_requests", "project_id,state",
             lambda row: row.get("state") == "done"),
        ):
            key = "id" if relation == "projects" else "project_id"
            try:
                rows = (
                    self.client.table(relation).select(columns)
                    .in_(key, ids).execute().data or []
                )
            except Exception as error:
                if _is_missing(error) or "tombstoned_at" in str(error):
                    continue
                raise
            erased |= {str(row[key]) for row in rows if row.get(key) and keep(row)}
        return erased

    def archived_projects(self, project_ids: Iterable[str]) -> set[str]:
        """The given projects their owner archived (N14). Empty before the
        column exists."""
        ids = sorted({str(p) for p in project_ids if _is_uuid(str(p))})
        if not ids or self.client is None:
            return set()
        try:
            rows = (
                self.client.table("projects").select("id,archived_at")
                .in_("id", ids).execute().data or []
            )
        except Exception as error:
            if _is_missing(error) or "archived_at" in str(error):
                return set()
            raise
        return {str(r["id"]) for r in rows if r.get("id") and r.get("archived_at")}

    def queue(self, states: Iterable[str] = OPEN_STATES, limit: int = 200) -> list[dict]:
        """Operator queue, oldest due first."""
        if self.client is None:
            return []
        try:
            return (
                self.client.table("project_deletion_requests")
                .select(_COLUMNS)
                .in_("state", list(states))
                .order("due_at")
                .limit(int(limit))
                .execute().data or []
            )
        except Exception as error:
            if _is_missing(error):
                return []
            raise


def with_deletion_state(
    database: Any, trainings: list[dict], include_archived: bool = False,
) -> list[dict]:
    """Stamp each project in the picker feed with its open deletion request,
    or None (P1-A, N8): the picker shows "Deletion pending" and locks it.
    A project already erased (P1-B) is left out: its row and takes remain
    only as empty receipts (N9, N12). An archived project (N14) is left out
    too, unless the caller asks for it (Data & consent lists every project);
    each kept project says whether it is archived.

    Best effort: a failed read leaves the list as it was and logs, rather
    than failing the whole picker over a lock marker.
    """
    from services.parallel import run_in_parallel

    service = ProjectDeletionService(database)
    ids = [str(t.get("arc_id") or "") for t in trainings]

    def read_open() -> dict[str, dict]:
        try:
            return service.open_for_projects(ids)
        except Exception as error:
            logger.warning("project deletion state unavailable: %s", error)
            return {}

    def read_erased() -> set[str]:
        try:
            return service.erased_projects(ids)
        except Exception as error:
            logger.warning("erased projects unavailable: %s", error)
            return set()

    def read_archived() -> set[str]:
        try:
            return service.archived_projects(ids)
        except Exception as error:
            logger.warning("archived projects unavailable: %s", error)
            return set()

    # The three lock-state reads are independent and best-effort. Their
    # sequential sum dominated the project-list response even though only the
    # slowest read needs to be on the critical path.
    open_requests, erased, archived = run_in_parallel(
        read_open, read_erased, read_archived,
    )
    trainings = [
        t for t in trainings
        if str(t.get("arc_id") or "") not in erased
        and (include_archived or str(t.get("arc_id") or "") not in archived)
    ]
    for training in trainings:
        training["deletion"] = public_view(
            open_requests.get(str(training.get("arc_id"))))
        training["archived"] = str(training.get("arc_id") or "") in archived
    return trainings

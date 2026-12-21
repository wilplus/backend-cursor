"""Canonical Project/Take repository over the historical persistence schema.

Only this adapter knows that a Project is still mirrored to ``arc_id`` and a
Take is stored in ``v2_sessions``. Product services must use canonical names.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from services.canonical_product import OwnerPrincipal, Project


class ProjectOwnershipError(LookupError):
    pass


@dataclass(frozen=True)
class ProjectOwner:
    principal: OwnerPrincipal
    guest_token: str | None = None


class ProjectRepository:
    def __init__(self, database):
        self.database = database

    def owner_for_user(self, user_id: str) -> OwnerPrincipal:
        row = self.database.get_owner_principal_for_user(str(user_id))
        if not row:
            row = self.database.create_user_owner_principal(str(user_id))
        if not row:
            raise ProjectOwnershipError("could not establish project owner")
        return OwnerPrincipal(str(row["id"]), str(user_id), False)

    def create_guest_owner(self, principal_id: str, secret_hash: str) -> OwnerPrincipal:
        row = self.database.create_guest_owner_principal(
            str(principal_id), str(secret_hash))
        if not row:
            raise ProjectOwnershipError("could not establish guest owner")
        return OwnerPrincipal(str(row["id"]), None, True)

    def get_principal(self, principal_id: str) -> dict | None:
        return self.database.get_owner_principal(str(principal_id))

    def create_project(
        self,
        *,
        project_id: str,
        owner_principal_id: str,
        display_name: str,
        setup: Mapping[str, Any],
        presentation_ref: str | None,
    ) -> Project:
        row = self.database.create_project({
            "id": str(project_id),
            "owner_principal_id": str(owner_principal_id),
            "display_name": display_name,
            "setup": dict(setup),
            "presentation_ref": presentation_ref,
        })
        if not row:
            raise ProjectOwnershipError("could not create project")
        return Project(
            id=str(row["id"]),
            owner_principal_id=str(row["owner_principal_id"]),
            display_name=str(row.get("display_name") or "Presentation"),
            setup=row.get("setup") if isinstance(row.get("setup"), dict) else {},
        )


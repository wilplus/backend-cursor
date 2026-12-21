"""Project deletion requests. Founder keeps Project deletions."""
from __future__ import annotations

import logging

import sentry_sdk
from flask import jsonify, request

from auth import require_auth
from routes.admin import require_admin
from routes.v2.blueprint import v2_bp
from routes.v2.common import _is_valid_uuid
from services.db import db
from services.project_deletion import (
    ProjectDeletionError,
    ProjectDeletionService,
    public_view,
)
from services.project_repository import ProjectOwnershipError, ProjectRepository

logger = logging.getLogger(__name__)


def _project_names(rows: list) -> dict[str, str]:
    ids = [str(r["project_id"]) for r in rows if r.get("project_id")]
    if not ids:
        return {}
    projects = (db.client.table("projects")
                .select("id,display_name").in_("id", ids)
                .execute().data or [])
    return {str(p["id"]): str(p.get("display_name") or "") for p in projects}


def _deletion_owner(project_id: str):
    if not _is_valid_uuid(project_id):
        return None, (jsonify({"code": "INVALID_INPUT",
                               "error": "project_id must be a UUID"}), 400)
    repository = ProjectRepository(db)
    try:
        principal = repository.owner_for_user(str(getattr(request, "user_id", "")))
    except ProjectOwnershipError:
        return None, (jsonify({"code": "PROJECT_NOT_FOUND",
                               "error": "Project not found"}), 404)
    return principal, None


def _deletion_error(error: ProjectDeletionError):
    return jsonify({"code": error.code, "error": error.message}), error.status


@v2_bp.route("/projects/<project_id>/deletion-request", methods=["POST"])
@require_auth
def v2_request_project_deletion(project_id: str):
    principal, failure = _deletion_owner(project_id)
    if failure:
        return failure
    body = request.get_json(silent=True) or {}
    key = str(body.get("idempotency_key") or "").strip()
    if not key or len(key) > 200:
        return jsonify({"code": "INVALID_INPUT",
                        "error": "idempotency_key is required"}), 400
    try:
        row = ProjectDeletionService(db).request(principal.id, project_id, key)
    except ProjectDeletionError as error:
        return _deletion_error(error)
    except Exception as error:
        logger.error("project deletion request failed project=%s: %s",
                     project_id, error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR",
                        "error": "Could not request deletion"}), 500
    return jsonify({"deletion": public_view(row)}), 201


@v2_bp.route("/projects/<project_id>/deletion-request", methods=["DELETE"])
@require_auth
def v2_cancel_project_deletion(project_id: str):
    principal, failure = _deletion_owner(project_id)
    if failure:
        return failure
    try:
        row = ProjectDeletionService(db).cancel(principal.id, project_id)
    except ProjectDeletionError as error:
        return _deletion_error(error)
    except Exception as error:
        logger.error("project deletion cancel failed project=%s: %s",
                     project_id, error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR",
                        "error": "Could not cancel deletion"}), 500
    return jsonify({"deletion": public_view(row)}), 200


@v2_bp.route("/admin/project-deletions/<request_id>/confirm", methods=["POST"])
@require_admin
def v2_admin_confirm_project_deletion(request_id: str):
    if not _is_valid_uuid(request_id):
        return jsonify({"code": "INVALID_INPUT", "error": "Invalid request id"}), 400
    operator = str(getattr(request, "user_id", "") or "")
    if not _is_valid_uuid(operator):
        return jsonify({"code": "INVALID_INPUT", "error": "Invalid operator"}), 400
    try:
        row = ProjectDeletionService(db).confirm(request_id, operator)
    except ProjectDeletionError as error:
        return _deletion_error(error)
    except Exception as error:
        logger.error("project deletion confirm failed request=%s: %s",
                     request_id, error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR",
                        "error": "Could not confirm deletion"}), 500
    return jsonify({"deletion": public_view(row),
                    "purge_request_id": str(row.get("purge_request_id") or "")}), 200


@v2_bp.route("/admin/deletions", methods=["GET"])
@require_admin
def v2_admin_deletions():
    from services.deletion_completion import review_queue
    try:
        queue = review_queue(db)
    except Exception as error:
        logger.error("admin deletions read failed: %s", error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR",
                        "error": "Could not load deletions"}), 500
    response = jsonify(queue)
    response.headers["Cache-Control"] = "no-store"
    return response, 200


@v2_bp.route("/admin/project-deletions", methods=["GET"])
@require_admin
def v2_admin_project_deletions():
    try:
        chat_rows = (db.client.table("own_chats")
                     .select("id,user_id,deletion_requested_at")
                     .not_.is_("deletion_requested_at", "null")
                     .order("deletion_requested_at").execute().data or [])
        chat_requests = [row for row in chat_rows if isinstance(row, dict)]
        rows = ProjectDeletionService(db).queue()
        names = _project_names(rows)
    except Exception as error:
        logger.error("admin project deletions failed: %s", error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR",
                        "error": "Could not load project deletions"}), 500
    return jsonify({"requests": [
        {**(public_view(r) or {}),
         "acquisition_principal_id": str(r.get("acquisition_principal_id")),
         "confirmed_at": r.get("confirmed_at"),
         "project_name": names.get(str(r.get("project_id")), "")}
        for r in rows
    ], "archived_chat_requests": chat_requests}), 200

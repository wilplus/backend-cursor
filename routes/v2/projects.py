"""A signed-in person can ask to delete one of their own projects."""
from __future__ import annotations

import logging

import sentry_sdk
from flask import jsonify, request

from auth import require_auth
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


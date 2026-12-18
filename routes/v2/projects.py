"""Canonical Project lifecycle and guest-owner claim routes."""
from __future__ import annotations

import logging
import uuid

import sentry_sdk
from flask import jsonify, request

from auth import optional_auth, require_auth
from routes.admin import require_admin
from routes.v2.blueprint import v2_bp
from services.db import db
from services.rate_limits import guest_identity_limit
from services.project_ownership import (
    GUEST_OWNER_HEADER,
    issue_guest_owner,
    parse_guest_owner_token,
    verify_guest_owner,
)
from services.project_repository import ProjectOwnershipError, ProjectRepository
from services.project_deletion import (
    ProjectDeletionError,
    ProjectDeletionService,
    public_view,
)
from services.project_archive import ProjectArchiveError, ProjectArchiveService
from services.project_naming import (
    PROJECT_NAME_INVALID_MESSAGE,
    normalize_project_name,
)
from services.project_rename import ProjectRenameError, ProjectRenameService
from services.lab_send import send_lab_recording_to_coach
from routes.v2.common import _is_valid_uuid


logger = logging.getLogger(__name__)


_POST_SIGNUP_CONFIRMATION = {
    "headline": "We're on it.",
    "body": (
        "A human reviews every recording personally — your full "
        "analysis lands within one business day."
    ),
}


def _request_guest_token() -> str | None:
    return request.headers.get(GUEST_OWNER_HEADER)


def _existing_guest_principal(repository: ProjectRepository) -> str | None:
    token = _request_guest_token()
    parsed = parse_guest_owner_token(token)
    if not parsed:
        return None
    principal_id, _ = parsed
    return verify_guest_owner(token, repository.get_principal(principal_id))


def _create_or_reuse_project(repository, principal_id, display_name, setup, presentation_ref, chat):
    if not chat:
        project = repository.create_project(
            project_id=str(uuid.uuid4()), owner_principal_id=principal_id,
            display_name=display_name, setup=setup, presentation_ref=presentation_ref,
        )
        return project.id, project.display_name

    # Concurrent requests for the same unlinked chat converge on one project.
    # An existing link may also come from the normal microphone path.
    existing = chat.get("arc_id")
    project_id = str(existing or uuid.uuid5(uuid.NAMESPACE_URL, f"willpowerlab:chat-project:{chat['id']}"))
    try:
        row = repository.require_owned_project(project_id, principal_id)
    except ProjectOwnershipError:
        if existing:
            raise
        try:
            project = repository.create_project(
                project_id=project_id, owner_principal_id=principal_id,
                display_name=display_name, setup=setup, presentation_ref=presentation_ref,
            )
        except ProjectOwnershipError:
            row = repository.require_owned_project(project_id, principal_id)
        else:
            return project.id, project.display_name
    return str(row["id"]), str(row.get("display_name") or display_name)


def _chat_project_scope(body: dict, user_id: str | None) -> tuple[dict | None, str]:
    from services import own_chats, speaking_setup

    chat_id = body.get("own_chat")
    if chat_id is None:
        return None, ""
    if not user_id or not isinstance(chat_id, str) or not _is_valid_uuid(chat_id):
        raise LookupError("Chat not found.")
    chat = own_chats.owned(db, user_id, chat_id)
    if not chat or chat.get("archived_at") or chat.get("deletion_requested_at"):
        raise LookupError("Chat not found.")
    return chat, speaking_setup.recording_topic(speaking_setup.load(db, user_id, chat_id))


# removed with the MVP: @v2_bp.route("/projects", methods=["POST"])
@guest_identity_limit
@optional_auth
def v2_create_project():
    """Create the immutable Project before Take 1, signed in or as a guest."""
    from services.membership import refusal
    refused = refusal(db, getattr(request, "user_id", None))
    if refused is not None:  # by invitation (N471): members only
        return jsonify(refused[0]), refused[1]
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"code": "INVALID_INPUT",
                        "error": "project must be a JSON object"}), 400
    setup = body.get("setup") if isinstance(body.get("setup"), dict) else {}
    presentation_ref = body.get("presentation_ref")
    if presentation_ref is not None and not isinstance(presentation_ref, str):
        return jsonify({"code": "INVALID_INPUT",
                        "error": "presentation_ref must be a string"}), 400

    from services import own_chats

    user_id = getattr(request, "user_id", None)
    repository = ProjectRepository(db)
    guest_token = None
    try:
        chat, saved_topic = _chat_project_scope(body, user_id)
        name = saved_topic or body.get("display_name") or body.get("topic") or "Presentation"
        try:
            display_name = normalize_project_name(name)
        except ValueError:
            return jsonify({"code": "INVALID_INPUT", "error": PROJECT_NAME_INVALID_MESSAGE}), 400
        if saved_topic:
            setup = {**setup, "topic": saved_topic}
        if user_id:
            principal = repository.owner_for_user(str(user_id))
        else:
            existing_id = _existing_guest_principal(repository)
            if existing_id:
                row = repository.get_principal(existing_id) or {}
                from services.canonical_product import OwnerPrincipal
                principal = OwnerPrincipal(str(row["id"]), None, True)
            else:
                issued = issue_guest_owner()
                principal = repository.create_guest_owner(
                    issued.principal_id, issued.secret_hash)
                guest_token = issued.token
        project_id, name = _create_or_reuse_project(
            repository, principal.id, display_name, setup, presentation_ref, chat,
        )
        if chat:
            linked = own_chats.attach_project(db, user_id, chat["id"], project_id)
            if not linked or str(linked.get("arc_id")) != project_id:
                return jsonify({"code": "CHAT_LINK_CONFLICT", "error": "Couldn’t open this chat’s project."}), 409
        payload = {
            "project_id": project_id,
            "display_name": name,
            "owner_principal_id": principal.id,
        }
        if guest_token:
            payload["guest_owner_token"] = guest_token
        return jsonify(payload), 201
    except LookupError:
        return jsonify({"code": "NOT_FOUND", "error": "Chat not found."}), 404
    except ProjectOwnershipError as error:
        return jsonify({"code": "PROJECT_CREATE_FAILED",
                        "error": str(error)}), 500
    except Exception as error:
        logger.error("project create failed: %s", error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR",
                        "error": "Failed to create project"}), 500


def _already_claimed(principal: dict | None) -> bool:
    """A guest principal some account has already claimed.

    A REPEATED CLAIM IS ANSWERED, NOT REFUSED (founder 2026-10-20: "after I
    sign up ... it shows me a button like my take was not registered;
    particularly the new users"). A brand-new account's claim turns the guest
    principal into the account's own and erases its secret, so the guest
    check above refuses every later claim. The browser clears its guest token
    only when the claim's answer arrives; the email sign-up reloads the page
    at once, and a claim the server finished but the browser never heard back
    from left the token on the device. Every later claim was then a 403, and
    the hand-off that copies the guest's chat and sends the Take stopped at
    it on every load: an empty chat, as if the Take had never been made.

    Such a claim goes to the claim function, which answers it from its own
    record only for the same account presenting the same guest secret, and
    refuses anything else exactly as before. Nothing moves twice."""
    if not principal:
        return False
    return bool(principal.get("user_id") or principal.get("claimed_by_owner_principal_id"))


# removed with the MVP: @v2_bp.route("/projects/claim", methods=["POST"])
@require_auth
def v2_claim_guest_project_owner():
    """Atomically bind the complete guest-owned graph to this account."""
    repository = ProjectRepository(db)
    parsed = parse_guest_owner_token(_request_guest_token())
    if not parsed:
        return jsonify({"code": "INVALID_GUEST_OWNER",
                        "error": "A valid guest owner token is required"}), 400
    principal_id, supplied_hash = parsed
    principal = repository.get_principal(principal_id)
    if not verify_guest_owner(_request_guest_token(), principal) \
            and not _already_claimed(principal):
        return jsonify({"code": "INVALID_GUEST_OWNER",
                        "error": "Guest owner token was rejected"}), 403
    try:
        claimed = repository.claim_guest(
            principal_id, supplied_hash, str(request.user_id))
        return jsonify({
            "owner_principal_id": str(claimed["id"]),
            "user_id": str(request.user_id),
            "claimed": True,
        }), 200
    except ProjectOwnershipError as error:
        return jsonify({"code": "GUEST_OWNER_CLAIM_FAILED",
                        "error": str(error)}), 409


# removed with the MVP: @v2_bp.route(
# removed with the MVP:     "/projects/<project_id>/takes/<take_id>/send-to-coach",
# removed with the MVP:     methods=["POST"],
# removed with the MVP: )
@require_auth
def v2_send_project_take_to_coach(project_id: str, take_id: str):
    """Send one exact, authenticated Project Take to asynchronous review."""
    if not _is_valid_uuid(project_id) or not _is_valid_uuid(take_id):
        return jsonify({"code": "INVALID_INPUT",
                        "error": "project_id and take_id must be UUIDs"}), 400
    repository = ProjectRepository(db)
    try:
        user_id = str(getattr(request, "user_id", ""))
        principal = repository.owner_for_user(user_id)
        repository.require_owned_project(project_id, principal.id)
        repository.require_owned_take(project_id, take_id, principal.id)
    except ProjectOwnershipError:
        return jsonify({"code": "TAKE_NOT_FOUND",
                        "error": "Take not found"}), 404

    result = send_lab_recording_to_coach(take_id, user_id)
    if not result.get("ok"):
        if result.get("reason") == "processing_authorization_required":
            return jsonify({
                "code": result.get("code") or "PROCESSING_AUTHORIZATION_REQUIRED",
                "error": "Current processing authorization is required before coach review.",
                "project_id": project_id,
                "take_id": take_id,
            }), 403
        return jsonify({
            "code": "SEND_FAILED",
            "error": "Your take is safe, but it could not be sent for review. Please retry.",
            "project_id": project_id,
            "take_id": take_id,
        }), 500

    try:
        from services.arc_notifications import backfill_ideal_bubbles

        backfill_ideal_bubbles(db, user_id, project_id)
    except Exception as error:
        logger.warning(
            "coach send: ideal bubble backfill failed project=%s take=%s: %s",
            project_id, take_id, error,
        )
    return jsonify({
        "status": "ok",
        "state": "review_pending",
        "project_id": project_id,
        "take_id": take_id,
        "review_pending": True,
        "already_sent": bool(result.get("already_sent")),
        "post_signup_confirmation": _POST_SIGNUP_CONFIRMATION,
    }), 200


def _deletion_owner(project_id: str):
    """The signed-in owner principal, or a (response, status) to return."""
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
    """Ask for one owned project to be deleted (P1-A, decisions log N8;
    N48.4 Q17 A).

    A request, not a delete: the project is locked at once, its owner may
    cancel for seven days (`deletion.completes_after`), and then it is
    deleted by itself (0422). Idempotent on `idempotency_key`; asking again
    for a project with an open request returns that request.
    201 {deletion} · 400 · 404 not the owner's project · 503 not migrated.
    """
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
    logger.info("project deletion requested project=%s request=%s state=%s",
                project_id, row.get("id"), row.get("state"))
    return jsonify({"deletion": public_view(row)}), 201


def _archive(project_id: str, archive: bool):
    principal, failure = _deletion_owner(project_id)
    if failure:
        return failure
    service = ProjectArchiveService(db)
    try:
        row = (service.archive if archive else service.restore)(
            principal.id, project_id)
    except ProjectArchiveError as error:
        return jsonify({"code": error.code,
                        "error": "Project not found"
                        if error.status == 404 else error.code}), error.status
    except Exception as error:
        logger.error("project archive failed project=%s: %s",
                     project_id, error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR",
                        "error": "Could not update the project"}), 500
    logger.info("project %s project=%s",
                "archived" if archive else "restored", project_id)
    return jsonify({"project_id": row["project_id"],
                    "archived": bool(row.get("archived_at"))}), 200


# removed with the MVP: @v2_bp.route("/projects/<project_id>", methods=["PATCH"])
@require_auth
def v2_rename_project(project_id: str):
    """Rename one owned project; no project content or lifecycle state changes.

    200 {project_id, display_name} · 400 INVALID_INPUT · 404 PROJECT_NOT_FOUND.
    """
    principal, failure = _deletion_owner(project_id)
    if failure:
        return failure
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "display_name" not in body:
        return jsonify({"code": "INVALID_INPUT",
                        "error": PROJECT_NAME_INVALID_MESSAGE}), 400
    try:
        display_name = normalize_project_name(body.get("display_name"))
    except ValueError:
        return jsonify({"code": "INVALID_INPUT",
                        "error": PROJECT_NAME_INVALID_MESSAGE}), 400
    try:
        renamed = ProjectRenameService(db).rename(
            principal.id, project_id, display_name)
    except ProjectRenameError as error:
        return jsonify({"code": error.code,
                        "error": "Project not found"
                        if error.status == 404 else error.code}), error.status
    except Exception as error:
        logger.error("project rename failed project=%s: %s",
                     project_id, error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR",
                        "error": "Could not update the project"}), 500
    logger.info("project renamed project=%s", project_id)
    return jsonify(renamed), 200


# removed with the MVP: @v2_bp.route("/projects/<project_id>/archive", methods=["POST"])
@require_auth
def v2_archive_project(project_id: str):
    """Archive one owned project (N14): it leaves the project list; nothing
    is deleted. Idempotent. 200 {project_id, archived} · 400 · 404."""
    return _archive(project_id, True)


# removed with the MVP: @v2_bp.route("/projects/<project_id>/archive", methods=["DELETE"])
@require_auth
def v2_restore_project(project_id: str):
    """Bring an archived project back to the list (N14). Idempotent.
    200 {project_id, archived} · 400 · 404."""
    return _archive(project_id, False)


# removed with the MVP: @v2_bp.route("/projects/<project_id>/deck", methods=["PUT"])
@require_auth
def v2_update_project_deck(project_id: str):
    """Add or replace the project's deck, inside the project (N257). Body
    {slides: [{title, body}], presentation_ref: str|null}, validated as a
    Take's intake context. Stored for the next Take; no Take changes.
    200 {project_id, next_take} · 400 INVALID_INPUT · 404 PROJECT_NOT_FOUND."""
    from services.intake_context import IntakeContextError
    from services.slide_deck_update import DeckUpdateError, store_next_deck
    principal, failure = _deletion_owner(project_id)
    if failure:
        return failure
    try:
        stored = store_next_deck(db, project_id, principal.id,
                                 request.get_json(silent=True))
    except IntakeContextError as error:
        return jsonify({"code": "INVALID_INPUT", "error": str(error)}), 400
    except DeckUpdateError as error:
        return jsonify({"code": error.code, "error": error.message}), error.status
    except Exception as error:
        logger.error("project deck update failed project=%s: %s",
                     project_id, error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR",
                        "error": "Could not update the slides"}), 500
    logger.info("project deck stored project=%s next_take=%s",
                project_id, stored["next_take"])
    return jsonify(stored), 200


@v2_bp.route("/projects/<project_id>/deletion-request", methods=["DELETE"])
@require_auth
def v2_cancel_project_deletion(project_id: str):
    """Cancel a pending deletion inside its seven days (0422).
    200 {deletion} · 409 PROJECT_DELETION_NOT_PENDING (nothing pending),
    PROJECT_DELETION_ALREADY_CONFIRMED, PROJECT_DELETION_WINDOW_CLOSED."""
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
    logger.info("project deletion cancelled project=%s request=%s",
                project_id, row.get("id"))
    return jsonify({"deletion": public_view(row)}), 200


@v2_bp.route("/admin/project-deletions/<request_id>/confirm", methods=["POST"])
@require_admin
def v2_admin_confirm_project_deletion(request_id: str):
    """The operator confirms one project deletion (P1-B, N8). Creates the
    one-project purge request; the owner can no longer cancel. Nothing is
    deleted here: the purge runs when an operator runs
    scripts/run_phase1_data_purge.py, or by itself once the request's seven
    days are over (0422, services/deletion_completion.py), both only with
    PHASE1_PURGE_EXECUTION_ENABLED. Idempotent. Admin-only surface.
    200 {deletion, purge_request_id} · 400 · 404 · 409 no longer pending."""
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
    logger.info("project deletion confirmed request=%s purge=%s operator=%s",
                request_id, row.get("purge_request_id"), operator)
    return jsonify({"deletion": public_view(row),
                    "purge_request_id": str(row.get("purge_request_id") or "")}), 200


@v2_bp.route("/admin/deletions", methods=["GET"])
@require_admin
def v2_admin_deletions():
    """Deletions that complete by themselves (0422, N48.4 Q14 A, Q17 A):
    what is due, and what waits for a person because its purge met rows no
    rule decides (each with the targets that stopped it). Read only; the
    cron runs the deletions. Admin-only surface (ids and reason codes)."""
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
    """Operator queue (P1-A, N8): open project deletion requests, oldest due
    first; POST .../<request_id>/confirm confirms one (P1-B).
    Admin-only surface."""
    try:
        from services.own_chats import pending_deletion_requests

        chat_requests = pending_deletion_requests(db)
        rows = ProjectDeletionService(db).queue()
        ids = [str(r["project_id"]) for r in rows if r.get("project_id")]
        names: dict[str, str] = {}
        if ids:
            projects = (db.client.table("projects")
                        .select("id,display_name").in_("id", ids)
                        .execute().data or [])
            names = {str(p["id"]): str(p.get("display_name") or "")
                     for p in projects}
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

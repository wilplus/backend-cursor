"""A person's own chats: one kind of chat, decided by use (founder, N700).

  GET    /v2/user/own-chats                 the list, the newest used first
  POST   /v2/user/own-chats                 {title?} a new chat
  PATCH  /v2/user/own-chats/<id>            {title}, {archived}, or {deletion_requested}
  POST   /v2/user/own-chats/<id>/project    {arc_id} the chat's first Take or
                                            slides give it its project

The messages of one chat: GET /v2/user/lounge/messages?own=<id> (lounge.py).
"""
from __future__ import annotations

import logging

import sentry_sdk
from flask import jsonify, request

from auth import require_auth
from routes.v2.blueprint import v2_bp
from routes.v2.common import _is_valid_uuid
from services.db import db

logger = logging.getLogger(__name__)

_NOT_FOUND = ({"code": "NOT_FOUND", "error": "Not found."}, 404)


def _shape(chat: dict) -> dict:
    return {
        "id": str(chat.get("id")),
        "title": chat.get("title") or "",
        "arc_id": str(chat["arc_id"]) if chat.get("arc_id") else None,
        "section": chat.get("legacy_place"),
        "created_at": chat.get("created_at"),
        "last_used_at": chat.get("last_used_at"),
        "archived": bool(chat.get("archived_at")),
        "deletion_requested": bool(chat.get("deletion_requested_at")),
    }


@v2_bp.route("/user/own-chats", methods=["GET"])
@require_auth
def v2_own_chats_list():
    from services import own_chats
    try:
        chats = own_chats.list_chats(db, request.user_id)
        # Settings manages every saved record. Older clients also need
        # their archived rows in the original list for deletion requests.
        return jsonify({
            "chats": [_shape(c) for c in chats if c.get("archived_at") or not own_chats.retired_section(c)],
            "retired": [_shape(c) for c in chats if own_chats.retired_section(c)],
        }), 200
    except Exception as error:  # noqa: BLE001
        logger.error("own-chats list failed: %s", error, exc_info=True)
        sentry_sdk.capture_exception(error)
        return jsonify({"code": "V2_ERROR", "error": "Failed to load chats"}), 500


@v2_bp.route("/user/own-chats", methods=["POST"])
@require_auth
def v2_own_chats_create():
    from services import own_chats
    from config import Config
    body = request.get_json(silent=True) or {}
    created = True
    if not isinstance(body, dict):
        return jsonify({"code": "INVALID_INPUT", "error": "Invalid chat."}), 400
    if body.get("reuse_empty") is True:
        protected = body.get("protected", [])
        if not isinstance(protected, list) or len(protected) > 100 or not all(isinstance(v, str) and _is_valid_uuid(v) for v in protected):
            return jsonify({"code": "INVALID_INPUT", "error": "Invalid drafts."}), 400
        made, created = own_chats.open_empty(db, request.user_id, body.get("title") or "", protected)
    else:
        made = own_chats.create_chat(db, request.user_id, body.get("title"))
    if not made:
        return jsonify({"code": "V2_ERROR", "error": "Failed to make the chat"}), 500
    own_chats.touch(db, request.user_id, made.get("id"))
    if created and Config.SPEAKING_COACH_ENABLED:
        from services.speaking_setup import seed_introduction

        language = "pl" if body.get("locale") == "pl" or body.get("title") == "Nowy czat" else "en"
        try:
            seed_introduction(db, str(request.user_id), str(made["id"]), language)
        except Exception as error:  # noqa: BLE001 - a chat still opens if the welcome row could not be saved
            logger.warning("Introduction welcome not saved: %s", type(error).__name__)
    return jsonify({"chat": _shape(made)}), 201 if created else 200


@v2_bp.route("/user/own-chats/<chat_id>", methods=["PATCH"])
@require_auth
def v2_own_chats_rename(chat_id):
    from services import own_chats
    body = request.get_json(silent=True) or {}
    if body == {"started": True} and _is_valid_uuid(chat_id):
        updated = own_chats.start_draft(db, request.user_id, chat_id)
        return (jsonify({"chat": _shape(updated)}), 200) if updated else (jsonify(_NOT_FOUND[0]), 404)
    if isinstance(body, dict) and set(body) == {"archived"} and isinstance(body["archived"], bool):
        updated = own_chats.set_archived(db, request.user_id, chat_id, body["archived"])
        if not updated:
            return jsonify(_NOT_FOUND[0]), _NOT_FOUND[1]
        return jsonify({"chat": _shape(updated)}), 200
    if isinstance(body, dict) and set(body) == {"deletion_requested"} and isinstance(body["deletion_requested"], bool):
        if not _is_valid_uuid(chat_id):
            return jsonify(_NOT_FOUND[0]), _NOT_FOUND[1]
        updated = own_chats.set_deletion_requested(db, request.user_id, chat_id, body["deletion_requested"])
        if not updated:
            return jsonify(_NOT_FOUND[0]), _NOT_FOUND[1]
        return jsonify({"chat": _shape(updated)}), 200
    if not isinstance(body, dict) or set(body) != {"title"}:
        return jsonify({"code": "INVALID_INPUT", "error": "Provide a title, archive state or deletion request."}), 400
    if not own_chats.clean_title(body.get("title")):
        return jsonify({"code": "INVALID_INPUT", "error": "title: 1 to 200 characters"}), 400
    renamed = own_chats.rename_chat(db, request.user_id, chat_id, body.get("title"))
    if not renamed:
        return jsonify(_NOT_FOUND[0]), _NOT_FOUND[1]
    return jsonify({"chat": _shape(renamed)}), 200


@v2_bp.route("/user/own-chats/<chat_id>/project", methods=["POST"])
@require_auth
def v2_own_chats_project(chat_id):
    """The chat's project, from its first Take or slides. Only a project of
    the caller's own; a chat that has one keeps it."""
    from services import own_chats
    from services.user_trainings import list_trainings
    body = request.get_json(silent=True) or {}
    arc = str(body.get("arc_id") or "")
    mine = {str(p.get("arc_id")) for p in (list_trainings(db, request.user_id, every_project=False) or []) if isinstance(p, dict)}
    if not arc or arc not in mine:
        return jsonify(_NOT_FOUND[0]), _NOT_FOUND[1]
    chat = own_chats.attach_project(db, request.user_id, chat_id, arc)
    if not chat:
        return jsonify(_NOT_FOUND[0]), _NOT_FOUND[1]
    return jsonify({"chat": _shape(chat)}), 200

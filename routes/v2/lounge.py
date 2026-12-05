"""The Lounge thread persistence routes (BE contract 3.15).

  GET/POST/DELETE /v2/user/lounge/messages
  POST            /v2/user/lounge/after-take
  GET             /v2/user/product-discoveries

Moved verbatim out of ``routes/v2_routes.py`` (god-file split, phase 3);
bodies are byte-identical. Routes register on the SAME ``v2_bp`` object, so
endpoint names and the URL map are unchanged.

Formerly re-exported from the ``routes.v2_routes`` façade (removed 2026-09-14,
audit Q-A3); import from this module.
"""
import logging

import sentry_sdk
from flask import jsonify, request

from auth import require_auth
from routes.v2.blueprint import v2_bp
from services.db import db

logger = logging.getLogger(__name__)


# ── willab beta — Lounge thread persistence (BE contract §3.15) ─────
#
# Per-user Lounge chat thread that survives reload + device switch.
# FE rehydrates on mount (GET, cursor-paged) and appends per turn
# (POST, idempotent batch — also the merge-on-signup path). Text only,
# never audio; never in the coach packet; never profiled (§2/AC-6).
#
# Validation + page shaping live in services/lounge_messages.py; the
# queries in services/db.py. These handlers are thin auth + wiring.


@v2_bp.route("/user/product-discoveries", methods=["GET"])
@require_auth
def v2_user_product_discoveries_get():
    """Products introduced by durable, structured Lounge actions."""
    from services.product_discovery import shape_product_discoveries

    rows = db.list_user_product_discoveries(request.user_id)
    return jsonify(shape_product_discoveries(rows)), 200


@v2_bp.route("/user/lounge/moment/<snippet_id>", methods=["GET"])
@require_auth
def v2_user_lounge_moment_get(snippet_id):
    """Refresh playback for one referenced fragment in the caller's Take."""
    from routes.v2.common import _is_valid_uuid
    from services.lounge_clips import read_chat_moment

    take = request.args.get("take_session_id") or ""
    if not (_is_valid_uuid(snippet_id) and _is_valid_uuid(take)):
        return jsonify({"code": "INVALID_INPUT"}), 400
    try:
        moment = read_chat_moment(
            db, str(request.user_id), take, snippet_id,
            include_practice=request.args.get("intervention") == "ai_audio",
        )
    except Exception:
        logger.warning("chat moment could not be read", exc_info=True)
        return jsonify({"code": "MOMENT_UNAVAILABLE"}), 503
    if moment is None:
        return jsonify({"code": "NOT_FOUND"}), 404
    response = jsonify(moment)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@v2_bp.route("/user/chat-message-search", methods=["POST"])
@require_auth
def v2_user_chat_message_search():
    from services.chat_message_search import search
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"code": "INVALID_INPUT", "error": "Invalid search."}), 400
    try:
        response = jsonify(search(db, str(request.user_id), body.get("q"), body.get("cursor")))
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except ValueError as error:
        return jsonify({"code": "INVALID_INPUT", "error": str(error)}), 400


@v2_bp.route("/user/lounge/messages", methods=["GET"])
@require_auth
def v2_user_lounge_messages_get():
    """Rehydrate the Lounge thread (newest page) or page older.

    Query:
      limit  (default 50, max 200)  — page size
      before (ISO-8601, optional)   — cursor; rows strictly older than
                                      this. Absent → latest page.
      place  ("speaking"|"principles"|"will", optional) — only the rows of that chat
                                      (N635, for the chat builder's ring;
                                      services/lounge_messages.place_of).
                                      Absent → every row, as before.
      chat   (a host's chat id, optional) — only the caller's own rows of a
                                      Take made in that chat (N642 item 7,
                                      services/lounge_messages.host_rooms);
                                      404 when the caller is not in it.
                                      Not with ``place``.
    Every message carries "place": "speaking" | "principles" | "will", or
    "chat" with its "chat_id" for a row of a Take made in a host's chat.

    Response 200 (BE contract §3.15):
      {
        "messages": [ {id, client_id, role, kind, body, metadata,
                       client_created_at} ],   // ASC by client_created_at
        "has_more": bool,                       // older messages exist
        "oldest_cursor": "<iso>" | null         // pass as ?before= for
                                                // the next older page
      }

    No `before` → latest `limit` (bottom of thread). `before=<cursor>`
    → the page immediately older. Empty thread / missing table →
    empty page (the Lounge renders blank, never errors).
    """
    try:
        from services.lounge_messages import (
            LoungeValidationError,
            host_rooms,
            parse_chat,
            parse_limit,
            parse_place,
            placed_page,
            validate_before_cursor,
        )

        target = request.args.get("target")
        if target is not None:
            from routes.v2.common import _is_valid_uuid
            from services.chat_message_search import focused_lounge_message
            thread = request.args.get("thread")
            if not _is_valid_uuid(target) or not thread or not _is_valid_uuid(thread):
                return jsonify({"code": "INVALID_INPUT", "error": "Invalid message target."}), 400
            found = focused_lounge_message(db, str(request.user_id), thread, target)
            return jsonify({"messages": found, "has_more": False, "oldest_cursor": None}), 200

        limit = parse_limit(request.args.get("limit"))
        try:
            before = validate_before_cursor(request.args.get("before"))
            place = parse_place(request.args.get("place"))
            chat = parse_chat(request.args.get("chat"))
            own_id = request.args.get("own") or None
            if sum(bool(x) for x in (place, chat, own_id)) > 1:
                raise LoungeValidationError("place, chat and own: one of them")
        except LoungeValidationError as ve:
            return jsonify({"code": "INVALID_INPUT", "error": str(ve)}), 400

        rooms = host_rooms(db, request.user_id)
        if chat is not None and chat not in rooms.chats:
            return jsonify({"code": "NOT_FOUND", "error": "Not found."}), 404
        own = None
        if own_id:
            from services import own_chats
            chats = own_chats.list_chats(db, request.user_id)
            if own_id not in {str(c.get("id")) for c in chats}:
                return jsonify({"code": "NOT_FOUND", "error": "Not found."}), 404
            take_arcs = own_chats.take_projects(db, request.user_id)

            def own(row, _chats=chats, _takes=take_arcs, _id=own_id):
                return own_chats.chat_of_row(row, _chats, _takes) == _id

        from services.request_context import lap
        with lap("page"):
            page = placed_page(
                lambda n, cursor: db.get_lounge_messages_page(request.user_id, limit=n, before=cursor),
                limit, before, place, rooms, chat, own,
            )
        from routes.v2.common import _resolve_snippet_audio_url
        from services.audio_ref_resolver import resolve_playable_ref
        from services.lounge_clips import enrich_page
        # Fresh links and the Ideal Text bubble's "new", read side by side
        # (founder 2026-10-18).
        # Each row says its own chat (N700): one page serves every chat.
        from services.own_chats import label_page, read_chats
        label_page(page.get("messages") or [], read_chats(db, request.user_id))
        enrich_page(page, request.user_id, db,
                    resolve_snippet=_resolve_snippet_audio_url,
                    resolve_ref=resolve_playable_ref,
                    with_flags=before is None)
        return jsonify(page), 200

    except Exception as e:
        logger.error(
            "user/lounge/messages GET failed: %s", e, exc_info=True,
        )
        sentry_sdk.capture_exception(e)
        # Soft-fail to an empty page so the Lounge mounts rather than
        # showing an error on its home surface.
        return jsonify({
            "messages": [], "has_more": False, "oldest_cursor": None,
        }), 200


@v2_bp.route("/user/lounge/messages", methods=["POST"])
@require_auth
def v2_user_lounge_messages_post():
    """Idempotent batch append (also the merge-on-signup path).

    Body:
      { "messages": [ { client_id, role, kind, body, metadata?,
                        client_created_at } ] }

    The FE sends the user turn + bot reply together after each turn
    (FE-append, §7.6), and system lines as they happen. On signup it
    replays the localStorage thread as batches through THIS endpoint
    (§7.8 — no separate /merge alias); client_created_at preserves
    order, client_id prevents dupes.

    Idempotent on (user_id, client_id) — re-sending a stored client_id
    is a no-op upsert, not a duplicate.

    Responses:
      200 { "messages": [ ...persisted rows with server id ] }
      422 INVALID_INPUT — validator rejected (role/kind enum, non-UUID
                          client_id, bad client_created_at, batch over
                          200, body over cap)
      500 V2_ERROR — persist failed
    """
    try:
        from services.lounge_messages import (
            LoungeValidationError,
            validate_lounge_batch,
        )

        body = request.get_json(silent=True) or {}
        try:
            cleaned = validate_lounge_batch(body)
        except LoungeValidationError as ve:
            return jsonify({"code": "INVALID_INPUT", "error": str(ve)}), 422

        persisted = db.insert_lounge_messages(request.user_id, cleaned)
        if not persisted:
            return jsonify({
                "code": "V2_ERROR",
                "error": "Failed to persist lounge messages",
            }), 500

        logger.info(
            "user/lounge/messages.append user=%s count=%d",
            request.user_id, len(cleaned),
        )
        return jsonify({"messages": persisted}), 200

    except Exception as e:
        logger.error(
            "user/lounge/messages POST failed: %s", e, exc_info=True,
        )
        sentry_sdk.capture_exception(e)
        return jsonify({
            "code": "V2_ERROR",
            "error": "Failed to append lounge messages",
        }), 500


@v2_bp.route("/user/lounge/after-take", methods=["POST"])
@require_auth
def v2_user_lounge_after_take_post():
    """The Take's ask closed in the Lounge (its form: Save, Not now, See
    prices...): the chain after the Take advances under the newest row, to
    its next ask or, with none left, to the closing message (founder
    2026-10-20: one action at a time, N89; "Good job. See you next time.",
    N294; services/after_take.py), never past Will's question while it
    waits for its answer (N406 item 1). No body.

    Responses:
      200 { "message": the last row written, or null when nothing was held;
            "rows": every row written }
      500 V2_ERROR
    """
    try:
        from services.after_take import release_from_lounge
        rows = release_from_lounge(db, str(request.user_id))
        return jsonify({"message": rows[-1] if rows else None, "rows": rows}), 200
    except Exception as e:
        logger.error("user/lounge/after-take failed: %s", e, exc_info=True)
        sentry_sdk.capture_exception(e)
        return jsonify({"code": "V2_ERROR", "error": "Failed to show the message"}), 500


@v2_bp.route("/user/lounge/visit", methods=["POST"])
@require_auth
def v2_user_lounge_visit_post():
    """The speaker opened the app (the Lounge, once a visit): the WhatsApp
    ask that waited for this visit is made when due (founder 2026-10-31,
    N294 item 8, N295; services/after_take.py ``visit``), and the one ask
    for the bar at the top of the chat comes back (N391; the same as GET
    /v2/user/asks/next).

    Responses:
      200 { "ask": the bar's ask, or null }
      500 V2_ERROR
    """
    try:
        from services import person_asks
        from services.after_take import visit
        visit(db, str(request.user_id))
        return jsonify({"ask": person_asks.next_for(str(request.user_id))}), 200
    except Exception as e:
        logger.error("user/lounge/visit failed: %s", e, exc_info=True)
        sentry_sdk.capture_exception(e)
        return jsonify({"code": "V2_ERROR", "error": "Failed to open the Lounge"}), 500


@v2_bp.route("/user/lounge/messages", methods=["DELETE"])
@require_auth
def v2_user_lounge_messages_delete():
    """Clear the user's entire Lounge thread (BE contract §3.14 —
    user-deletable privacy commitment). Account deletion is handled
    separately by the ON DELETE CASCADE FK; this is the explicit
    'clear my Lounge' action.

    Responses:
      204 — thread cleared
      500 V2_ERROR — delete failed
    """
    try:
        ok = db.delete_lounge_messages_for_user(request.user_id)
        if not ok:
            return jsonify({
                "code": "V2_ERROR",
                "error": "Failed to clear lounge thread",
            }), 500
        logger.info("user/lounge/messages.cleared user=%s", request.user_id)
        return ("", 204)
    except Exception as e:
        logger.error(
            "user/lounge/messages DELETE failed: %s", e, exc_info=True,
        )
        sentry_sdk.capture_exception(e)
        return jsonify({
            "code": "V2_ERROR",
            "error": "Failed to clear lounge thread",
        }), 500


@v2_bp.route("/user/coach-feedback/seen", methods=["POST"])
@require_auth
def v2_user_coach_feedback_seen():
    """The walk showed the speaker a coach item (D-FW-5): the Take's coach
    note (body {take_session_id}) or one moment (body {take_session_id,
    snippet_id}). Clears the Lounge bubble's "new" for that item until the
    coach publishes something newer.

    Responses: 200 {"seen": true}; 400 INVALID_INPUT; 404 NOT_FOUND (not the
    caller's Take); 500 V2_ERROR."""
    from services.coach_feedback_signal import mark_seen

    status, body = mark_seen(db, request.user_id,
                             request.get_json(silent=True))
    return jsonify(body), status

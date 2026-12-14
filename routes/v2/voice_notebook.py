"""The founder's voice notebook (Will learning plan, step 1; founder
2026-10-20). Service: services/voice_notebook.py.

  GET  /v2/notebook/state    {enabled, consented, max_seconds}
  POST /v2/notebook/ask      the question before the first note, in the thread
  POST /v2/notebook/consent  {choice: yes | not_now, source?: chat | dump_screen}
  POST /v2/notebook/notes    multipart: audio (≤ 5 min), duration_ms, key, live_ms
  POST /v2/notebook/live     multipart: audio, a few seconds → {text} (N194)
  POST /v2/notebook/live-session  → {value, expires_at, model, rate}: a
                             short-lived key to stream the note (N396)
  POST /v2/notebook/fix      {client_id, text}: a voice note's words fixed
  GET  /v2/notebook/sunday/<id>  read a previously written Sunday note

GET state takes ?tz=<IANA zone> for local dates in the private notebook.

A person without the notebook gets enabled false from state and 404 from
the rest. The recording's transcription runs under the caller's
processing authorization (``phase1_provider_route``), like the chat.
"""
import logging

import sentry_sdk
from flask import jsonify, request

from auth import require_auth
from routes.v2.blueprint import v2_bp
from routes.v2.processing_authorization import phase1_provider_route
from services.db import db
from services.rate_limits import live_note_limit, llm_limit

logger = logging.getLogger(__name__)


def _error(e):
    return jsonify({"code": e.code, "error": str(e)}), e.status


@v2_bp.route("/notebook/state", methods=["GET"])
@require_auth
def v2_notebook_state():
    from services.utils import valid_zone
    from services.voice_notebook import opening_state
    now, consent = opening_state(db, str(request.user_id))
    zone = valid_zone(request.args.get("tz"))
    # Written when it changed, not on every open: the same zone again is
    # the same row, and the write was one more round trip before the answer.
    if now["consented"] and zone and consent.get("time_zone") != zone:
        db.set_voice_notebook_time_zone(str(request.user_id), zone)
    return jsonify(now), 200


@v2_bp.route("/notebook/ask", methods=["POST"])
@require_auth
def v2_notebook_ask():
    from services.voice_notebook import ask_rows, enabled
    if not enabled(db, str(request.user_id)):
        return jsonify({"code": "NOT_FOUND", "error": "Not found."}), 404
    return jsonify({"messages": ask_rows(db, str(request.user_id))}), 200


@v2_bp.route("/notebook/intro", methods=["POST"])
@require_auth
def v2_notebook_intro():
    """The Lounge opened (N411 items 1, 5): the notebook's introduction,
    opened by a strength Will spots in the last Takes, when it is due.

    Responses:
      200 { "messages": the rows written, usually [] }
    """
    from services.voice_notebook import intro_from_takes
    return jsonify({"messages": intro_from_takes(db, str(request.user_id))}), 200


@v2_bp.route("/notebook/consent", methods=["POST"])
@require_auth
def v2_notebook_consent():
    from services.voice_notebook import NotebookError, decide, follow_ups
    body = request.get_json(silent=True) or {}
    try:
        source = "dump_screen" if body.get("source") == "dump_screen" else "chat"
        messages = decide(db, str(request.user_id), str(body.get("choice") or ""), source=source)
        if any((m.get("metadata") or {}).get("voice_note") for m in messages):
            messages += follow_ups(db, str(request.user_id))
        return jsonify({"messages": messages}), 200
    except NotebookError as e:
        return _error(e)
    except Exception as e:
        logger.error("notebook consent failed: %s", e, exc_info=True)
        sentry_sdk.capture_exception(e)
        return jsonify({"code": "V2_ERROR", "error": "Failed to save the answer"}), 500


@v2_bp.route("/notebook/sales-step", methods=["POST"])
@phase1_provider_route
@llm_limit
@require_auth
def v2_notebook_sales_step():
    """A tap on one of the sale's four steps (N241 P2): the step, then Will's
    one change to it."""
    from services.sales_framing import SalesError, answer
    body = request.get_json(silent=True) or {}
    try:
        messages = answer(db, str(request.user_id), body.get("note"), body.get("step"))
        return jsonify({"messages": messages}), 200
    except SalesError as e:
        return _error(e)
    except Exception as e:
        logger.error("sales step failed: %s", e, exc_info=True)
        sentry_sdk.capture_exception(e)
        return jsonify({"code": "V2_ERROR", "error": "Failed to save the answer"}), 500


def _adapter(user_id: str):
    """The request's authorized adapter; outside enforcement, one with the
    person's principal (its permits are then no-ops, as everywhere)."""
    from services.authorized_provider import (
        AuthorizedProviderAdapter, ProviderCoordinates, scoped_adapter,
    )
    from services.rings import principal_for_user
    return scoped_adapter() or AuthorizedProviderAdapter(
        db, ProviderCoordinates(principal_for_user(user_id) or "", None, None))


@v2_bp.route("/notebook/notes", methods=["POST"])
@phase1_provider_route
@llm_limit
@require_auth
def v2_notebook_note():
    from services.voice_notebook import NotebookError, add_voice_note, enabled, follow_ups
    user_id = str(request.user_id)
    if not enabled(db, user_id):
        return jsonify({"code": "NOT_FOUND", "error": "Not found."}), 404
    upload = request.files.get("audio")
    if upload is None:
        return jsonify({"code": "EMPTY_AUDIO", "error": "No audio."}), 400
    try:
        duration = int(request.form.get("duration_ms") or 0) or None
    except ValueError:
        duration = None
    try:
        live_ms = int(request.form.get("live_ms") or 0) or None
    except ValueError:
        live_ms = None
    try:
        messages = add_voice_note(
            db, user_id, _adapter(user_id), upload.read(),
            filename=upload.filename or "note.webm",
            content_type=upload.mimetype or "audio/webm", duration_ms=duration,
            key=request.form.get("key"), live_ms=live_ms)
        return jsonify({"messages": messages + follow_ups(db, user_id)}), 200
    except NotebookError as e:
        return _error(e)
    except Exception as e:
        logger.error("voice note failed: %s", e, exc_info=True)
        sentry_sdk.capture_exception(e)
        return jsonify({"code": "V2_ERROR", "error": "Failed to keep the note"}), 500


@v2_bp.route("/notebook/live", methods=["POST"])
@phase1_provider_route
@live_note_limit
@require_auth
def v2_notebook_live():
    """The words so far of a note being said (N194); nothing is kept."""
    from services.voice_notebook import NotebookError, enabled, preview
    user_id = str(request.user_id)
    if not enabled(db, user_id):
        return jsonify({"code": "NOT_FOUND", "error": "Not found."}), 404
    upload = request.files.get("audio")
    if upload is None:
        return jsonify({"code": "EMPTY_AUDIO", "error": "No audio."}), 400
    try:
        text = preview(db, user_id, _adapter(user_id), upload.read(),
                       filename=upload.filename or "piece.webm")
        return jsonify({"text": text}), 200
    except NotebookError as e:
        return _error(e)
    except Exception as e:
        logger.warning("live note piece failed: %s", e, exc_info=True)
        return jsonify({"code": "V2_ERROR", "error": "Failed to hear the piece"}), 500


@v2_bp.route("/notebook/live-session", methods=["POST"])
@phase1_provider_route
@live_note_limit
@require_auth
def v2_notebook_live_session():
    """A short-lived key to stream a note being said (N396); nothing is
    kept."""
    from services.voice_notebook import NotebookError, live_session
    try:
        return jsonify(live_session(db, str(request.user_id), _adapter(str(request.user_id)))), 200
    except NotebookError as e:
        return _error(e)
    except Exception as e:
        logger.warning("live note session failed: %s", e, exc_info=True)
        return jsonify({"code": "V2_ERROR", "error": "Failed to open the live words"}), 500


@v2_bp.route("/notebook/fix", methods=["POST"])
@require_auth
def v2_notebook_fix():
    """A voice note's words fixed by the person (N194)."""
    from services.voice_notebook import NotebookError, fix_note
    body = request.get_json(silent=True) or {}
    try:
        row = fix_note(db, str(request.user_id), str(body.get("client_id") or ""),
                       str(body.get("text") or ""))
        return jsonify({"messages": [row]}), 200
    except NotebookError as e:
        return _error(e)
    except Exception as e:
        logger.error("voice note fix failed: %s", e, exc_info=True)
        sentry_sdk.capture_exception(e)
        return jsonify({"code": "V2_ERROR", "error": "Failed to keep the words"}), 500


@v2_bp.route("/notebook/sunday/<note_id>", methods=["GET"])
@require_auth
def v2_sunday_note_state(note_id):
    """Previous clients can still read a saved note. Its workflow is closed."""
    from services.sunday_note import state
    from services.voice_notebook import enabled
    user_id = str(request.user_id)
    note = state(db, user_id, str(note_id)) if enabled(db, user_id) else None
    if not note:
        return jsonify({"code": "NOT_FOUND", "error": "Not found."}), 404
    return jsonify(note), 200

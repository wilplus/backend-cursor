"""The chat's read of one written support. N782, N785.

The ladder already decided. These routes hand the chat the sentence it
stored, record a skip, and check a try from the recording the speaker
already authorized. A measure, a cause, and a decision are not in the body.
"""

from flask import jsonify, request

from auth import require_auth
from routes.v2.arcs import _arc_owned_by_caller
from routes.v2.blueprint import v2_bp
from routes.v2.common import _is_valid_uuid
from services.chat_voice_attempt import receipt_payload
from services.db import db
from services.refusal import Refusal
from services.tremble_support_chat import for_speaker, note_skip, note_try

_ROOT = "/explore/arc/<arc_id>/tremble-support"


def _take(arc_id: str, take_id: str):
    if not _is_valid_uuid(arc_id) or not _is_valid_uuid(take_id):
        return None
    owned, sessions = _arc_owned_by_caller(arc_id)
    if not owned or not any(str(session.get("id") or "") == take_id for session in sessions):
        return None
    return take_id


def _body(payload: dict):
    try:
        return jsonify(ok=True, **payload)
    except TypeError:
        return jsonify(ok=True)


@v2_bp.route(_ROOT, methods=["GET"])
@require_auth
def tremble_support_read(arc_id):
    take_id = _take(arc_id, str(request.args.get("take_session_id") or ""))
    if take_id is None:
        return jsonify(ok=False, error="not found"), 404
    try:
        return _body(for_speaker(db, str(request.user_id or ""), take_id))
    except Refusal:
        return jsonify(ok=False, error="not found"), 500


@v2_bp.route(_ROOT + "/skip", methods=["POST"])
@require_auth
def tremble_support_skip(arc_id):
    payload = request.get_json(silent=True) or {}
    take_id = _take(arc_id, str(payload.get("take_session_id") or ""))
    if take_id is None:
        return jsonify(ok=False, error="not found"), 404
    try:
        return _body(note_skip(db, str(request.user_id or ""), take_id))
    except Refusal:
        return jsonify(ok=False, error="not found"), 500


@v2_bp.route(_ROOT + "/try", methods=["POST"])
@require_auth
def tremble_support_try(arc_id):
    payload = request.get_json(silent=True) or {}
    take_id = _take(arc_id, str(payload.get("take_session_id") or ""))
    if take_id is None:
        return jsonify(ok=False, error="not found"), 404
    heard = receipt_payload(payload.get("voice_receipt")) or {}
    caller = str(request.user_id or "")
    if str(heard.get("user_id") or "") != caller or str(heard.get("take_session_id") or "") != take_id:
        return _body({})
    try:
        return _body(note_try(
            db, caller, take_id, heard.get("words") or [],
            snippet_id=str(heard.get("snippet_id") or ""),
        ))
    except Refusal:
        return jsonify(ok=False, error="not found"), 500

"""Store one chat recording and leave the trembling number for the detector.

The speaker records in the chat. This route keeps the audio through the
processing-authorization path and does not transcribe, write Ideal Text, or
call a model. After the audio is stored, ``ask_ai_app`` asks the separate
AI app for the bubble and the generated clip. Until ``AI_APP_URL`` is set,
both stay empty. ``tremble_score`` stays empty.
"""
import uuid

from flask import jsonify, request

from auth import require_auth
from routes.v2.blueprint import v2_bp
from services.ai_app import ask_ai_app
from services.db import db
from services.lab_audio_storage import put_lab_audio_bytes
from services.membership import refusal
from services.processing_authorization import (
    ProcessingAuthorizationError,
    ProcessingAuthorizationService,
)

MAX_AUDIO_BYTES = 25 * 1024 * 1024


def _audio_file():
    upload = request.files.get("audio") or request.files.get("file")
    if upload is None or not upload.filename:
        return None, (jsonify({"code": "INVALID_INPUT", "error": "audio is required"}), 400)
    body = upload.read(MAX_AUDIO_BYTES + 1)
    if not body:
        return None, (jsonify({"code": "INVALID_INPUT", "error": "audio is empty"}), 400)
    if len(body) > MAX_AUDIO_BYTES:
        return None, (jsonify({"code": "INVALID_INPUT", "error": "audio is too large"}), 400)
    content_type = upload.mimetype or "application/octet-stream"
    return (body, content_type), None


@v2_bp.route("/mvp/recordings", methods=["POST"])
@require_auth
def v2_mvp_store_recording():
    user_id = str(getattr(request, "user_id", "") or "")
    refused = refusal(db, user_id)
    if refused is not None:
        return jsonify(refused[0]), refused[1]
    audio, error = _audio_file()
    if error is not None:
        return error
    body, content_type = audio
    service = ProcessingAuthorizationService(db)
    try:
        principal = service.resolve_acquisition_principal(user_id, user_id=user_id)
        service.require_current(principal, operation="recording")
    except ProcessingAuthorizationError as exc:
        return jsonify({"code": exc.code, "error": exc.message}), exc.status
    recording_id = str(uuid.uuid4())
    key = f"mvp/{user_id}/{recording_id}"
    bucket = put_lab_audio_bytes(key, body, content_type)
    drill = ask_ai_app(body, content_type, user_id)
    return jsonify({
        "recording_id": recording_id,
        "bucket": bucket,
        "tremble_score": None,
        "bubble": drill["bubble"],
        "clip_base64": drill["clip_base64"],
        "clip_type": drill["clip_type"],
    }), 201

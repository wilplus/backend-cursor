"""The dev AI workbench's private founder conversation and demo playback."""
from io import BytesIO

from flask import request, send_file

from routes.admin import require_founder
from routes.v2.blueprint import v2_bp
from routes.v2.speaking_calibration import _json
from services import founder_clip_chat, real_take_training
from services.db import db
from services.processing_authorization import ProcessingAuthorizationError
from services.rate_limits import llm_limit
from services.refusal import Refusal
from services.will_question import QuestionError

_PATH = "/user/speaking-patterns/founder-chat"


@v2_bp.route(_PATH, methods=["GET"])
@require_founder
def founder_chat_view():
    try:
        curator = str(request.user_id)
        if kind := request.args.get("activity"):
            return _json(founder_clip_chat.activity_list(db, curator, kind, request.args.get("offset", "0")))
        case = founder_clip_chat.case_for(db, curator, request.args)
        return _json(founder_clip_chat.view(db, case))
    except Refusal as error:
        return _json(error.body, error.status)


@v2_bp.route(_PATH, methods=["POST"])
@require_founder
@llm_limit
def founder_chat_write():
    try:
        curator = str(request.user_id)
        upload = request.files.get("audio")
        body = request.form if upload is not None else request.get_json(silent=True)
        if upload is None and not isinstance(body, dict):
            raise Refusal("INVALID_INPUT", "Add an audio file or message.")
        case = founder_clip_chat.case_for(db, curator, body)
        founder_clip_chat.save(db, case, body, upload)
        return _json(founder_clip_chat.view(db, case))
    except Refusal as error:
        return _json(error.body, error.status)
    except (ProcessingAuthorizationError, QuestionError) as error:
        return _json({"code": error.code, "error": str(error)}, error.status)


@v2_bp.route(_PATH + "/training", methods=["POST"])
@require_founder
def founder_training_preview():
    try:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise Refusal("INVALID_INPUT", "Choose a saved Take review.")
        return _json(real_take_training.preview_or_export(db, str(request.user_id), body))
    except Refusal as error:
        return _json(error.body, error.status)


@v2_bp.route(_PATH + "/audio/<event_id>", methods=["GET"])
@require_founder
def founder_chat_audio(event_id):
    try:
        audio, mime = founder_clip_chat.read_audio(db, str(request.user_id), event_id)
        response = send_file(BytesIO(audio), mimetype=mime, conditional=True)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    except Refusal as error:
        return _json(error.body, error.status)

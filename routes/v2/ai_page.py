"""The founder's AI page: recordings, moments, and one label at a time."""
from flask import request

from routes.admin import require_founder
from routes.v2.blueprint import v2_bp
from routes.v2.common import _is_valid_uuid
from routes.v2.speaking_calibration import _json
from services import ai_page
from services.db import db
from services.refusal import Refusal

_ROOT = "/admin/ai-page"


@v2_bp.route(_ROOT, methods=["GET"])
@require_founder
def ai_page_recordings():
    return _json(ai_page.recordings(db))


@v2_bp.route(_ROOT + "/upload", methods=["GET", "POST"])
@require_founder
def ai_page_upload():
    if request.method == "GET":
        return _json({"speakers": ai_page.upload_speakers(db, str(request.user_id))})
    try:
        payload, status = ai_page.begin_upload(
            db, str(request.user_id), request.files.get("audio_file"), request.form,
        )
    except Refusal as error:
        return _json(error.body, error.status)
    return _json(payload, status)


@v2_bp.route(_ROOT + "/<recording_id>/cards", methods=["GET", "POST"])
@require_founder
def ai_page_cards(recording_id):
    if not _is_valid_uuid(recording_id):
        return _json({"code": "NOT_FOUND"}, 404)
    try:
        if request.method == "GET":
            return _json(ai_page.writer_cards(
                db, recording_id, request.args.get("moment_id"), request.args.get("cause"),
            ))
        return _json(ai_page.save_writer_card(
            db, str(request.user_id), recording_id, request.get_json(silent=True),
        ))
    except Refusal as error:
        return _json(error.body, error.status)


@v2_bp.route(_ROOT + "/<recording_id>", methods=["GET", "POST"])
@require_founder
def ai_page_recording(recording_id):
    if not _is_valid_uuid(recording_id):
        return _json({"code": "NOT_FOUND"}, 404)
    try:
        if request.method == "GET":
            return _json(ai_page.open_recording(db, recording_id))
        return _json(ai_page.save_label(db, str(request.user_id), recording_id, request.get_json(silent=True)))
    except Refusal as error:
        return _json(error.body, error.status)

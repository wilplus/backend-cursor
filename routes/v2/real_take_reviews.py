"""Real Takes in the founder's existing Waiting Room."""
from flask import request

from routes.admin import require_founder
from routes.v2.blueprint import v2_bp
from routes.v2.common import _is_valid_uuid
from routes.v2.speaking_calibration import _json
from services import real_take_reviews
from services.db import db
from services.refusal import Refusal

_ROOT = "/user/speaking-patterns/real-takes"


@v2_bp.route(_ROOT, methods=["GET"])
@require_founder
def waiting_room_real_takes():
    if request.args.get("view") == "progress":
        return _json(real_take_reviews.progress(db, str(request.user_id)))
    offset = min(1_000_000, max(0, request.args.get("offset", 0, type=int)))
    return _json(real_take_reviews.page(db, str(request.user_id), request.args.get("room"), offset))


@v2_bp.route(_ROOT + "/<take_id>", methods=["GET", "POST"])
@require_founder
def waiting_room_real_take(take_id):
    if not _is_valid_uuid(take_id):
        return _json({"code": "NOT_FOUND"}, 404)
    curator = str(request.user_id)
    try:
        if request.method == "GET":
            return _json(real_take_reviews.open_take(db, curator, take_id, guided=request.args.get("guided") == "1"))
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _json({"code": "INVALID_REAL_TAKE_REVIEW"}, 400)
        return _json(real_take_reviews.save(db, curator, take_id, body))
    except Refusal as error:
        return _json(error.body, error.status)

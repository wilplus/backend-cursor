"""Founder-only draft for the just-confirmed fragment. No offer or retry routes."""
from flask import request

from routes.admin import require_founder
from routes.v2.blueprint import v2_bp
from routes.v2.common import _is_valid_uuid
from routes.v2.speaking_calibration import _json
from services import intervention_fragments
from services.db import db
from services.refusal import Refusal


@v2_bp.route("/admin/ai-page/<recording_id>/intervention-proposal", methods=["POST"])
@require_founder
def intervention_proposal(recording_id):
    """The client addresses a confirmed fragment. Only the server supplies its cause and words."""
    if not _is_valid_uuid(recording_id):
        return _json({"code": "NOT_FOUND"}, 404)
    body = request.get_json(silent=True)
    fields = ("moment_id", "rules_version", "fragment_id")
    if (not isinstance(body, dict) or set(body) != set(fields)
            or not all(isinstance(body[k], str) and body[k].strip() for k in fields)):
        return _json({"code": "INVALID_LABEL"}, 400)
    try:
        proposal = intervention_fragments.propose(db, str(request.user_id), recording_id,
                                                   body["moment_id"], body["rules_version"], body["fragment_id"])
    except Refusal as error:
        return _json(error.body, error.status)
    visible = ("proposal_id", "fragment_id", "start_ms", "end_ms", "kind", "text", "cards")
    return _json({"proposal": {k: proposal[k] for k in visible} if proposal else None})

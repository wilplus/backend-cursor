"""Compatibility state and withdrawal of consent for the retired Plan (N739)."""

import logging

import sentry_sdk
from flask import jsonify, request

from auth import require_auth
from routes.v2.blueprint import v2_bp
from services.db import db

logger = logging.getLogger(__name__)


@v2_bp.route("/plan", methods=["GET"])
@require_auth
def v2_plan_state():
    return jsonify({"enabled": False, "plan": None, "wrote": False}), 200


def _consent_view(user_id):
    from services import plan_consent as C

    saved = db.latest_plan_consent_event(user_id) or {}
    event = saved.get("event_kind")
    state = C.GRANTED if event == "grant" else C.DECLINED if event else C.UNANSWERED
    return {"enabled": state == C.GRANTED, "state": state, "messages": []}


@v2_bp.route("/plan/consent", methods=["GET"])
@require_auth
def v2_plan_consent_state():
    try:
        return jsonify(_consent_view(str(request.user_id))), 200
    except Exception as e:
        logger.error("plan consent state failed: %s", e, exc_info=True)
        sentry_sdk.capture_exception(e)
        return jsonify({"enabled": False, "state": "declined", "messages": []}), 200


@v2_bp.route("/plan/consent", methods=["POST"])
@require_auth
def v2_plan_consent_set():
    """Keep withdrawal available for previously saved personal answers."""
    from services import plan_consent as C

    uid = str(request.user_id)
    body = request.get_json(silent=True) or {}
    if body.get("on") is not False:
        return jsonify({"code": "NOT_FOUND", "error": "Not found."}), 404
    try:
        if _consent_view(uid)["enabled"]:
            C.withdraw(db, uid)
        return jsonify(_consent_view(uid)), 200
    except Exception as e:
        logger.error("plan consent change failed: %s", e, exc_info=True)
        sentry_sdk.capture_exception(e)
        return jsonify({"code": "V2_ERROR", "error": "Failed to keep the answer"}), 500

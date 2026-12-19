"""The person themself.

  PUT /v2/user/home-screen    they opened the app from their home screen
"""
from flask import Blueprint, jsonify, request

from auth import require_auth

people_bp = Blueprint("people", __name__)


def _reply(payload, status: int = 200):
    resp = jsonify(payload)
    resp.headers["Cache-Control"] = "no-store"
    return resp, status


@people_bp.route("/v2/user/home-screen", methods=["PUT"])
@require_auth
def my_home_screen():
    from services import admin_person
    user_id = str(getattr(request, "user_id", ""))
    return _reply({"home_screen_at": admin_person.mark_home_screen(user_id)})

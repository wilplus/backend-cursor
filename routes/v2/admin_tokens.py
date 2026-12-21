"""The admin probe every admin page asks.

  GET /v2/admin/whoami    200 {admin: true} for an admin, 403 otherwise
"""
from flask import Blueprint, jsonify

from routes.admin import require_admin

admin_tokens_bp = Blueprint("admin_tokens", __name__)


@admin_tokens_bp.route("/v2/admin/whoami", methods=["GET"])
@require_admin
def admin_whoami():
    resp = jsonify({"admin": True})
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200

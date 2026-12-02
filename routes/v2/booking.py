"""Read previously created bookings and payment confirmations."""
from __future__ import annotations


from flask import Blueprint, jsonify, request

from routes.admin import require_admin
from services import booking


booking_bp = Blueprint("booking", __name__)


def _reply(payload, status: int = 200):
    resp = jsonify(payload)
    resp.headers["Cache-Control"] = "no-store"
    return resp, status


@booking_bp.errorhandler(booking.BookingError)
def _refused(e: booking.BookingError):
    return _reply({"code": e.code, "error": str(e)}, e.status)


@booking_bp.route("/v2/booking/confirmation", methods=["GET"])
def booking_confirmation():
    row = booking.booking_for_guest(
        session_id=(request.args.get("session_id") or "").strip(),
        booking_id=(request.args.get("booking") or "").strip(),
    )
    if not row:
        return _reply({"code": "NOT_FOUND", "error": "No booking found"}, 404)
    return _reply(row)


@booking_bp.route("/v2/admin/booking", methods=["GET"])
@require_admin
def admin_booking():
    return _reply({"settings": booking.get_settings(), "bookings": booking.admin_bookings()})

"""
STORY    As a speaker with a previous booking, I can still read its confirmation.
OUTCOME  Old booking links cannot create meetings. Existing confirmations still resolve.
PROVES   test_retired_booking_does_not_open_checkout
WHY      N739 retires human-coach meetings and keeps prior confirmations.
"""
from flask import Flask

from routes.v2 import booking as route


def test_retired_booking_does_not_open_checkout(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(route.booking_bp)
    client = app.test_client()
    for path in ("/v2/booking/artur", "/v2/booking/artur/slots", "/v2/booking/artur/offer"):
        assert client.get(path).status_code == 404
    assert client.post("/v2/booking/artur/checkout", json={}).status_code == 404
    monkeypatch.setattr(route.booking, "booking_for_guest", lambda **_: {"status": "confirmed"})
    assert client.get("/v2/booking/confirmation?session_id=cs_prior").get_json() == {"status": "confirmed"}

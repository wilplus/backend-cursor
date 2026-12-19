"""
STORY    As a signed-in person, I want my chat recording stored, and no
         trembling number until the model returns one.
OUTCOME
  O1  A signed-in recording is stored through the processing-authorization
      path and the answer has no trembling number.
  O2  Without a sign-in the recording is refused.
PROVES   O1 -> test_a_recording_is_stored_with_no_trembling_number
         O2 -> test_a_recording_without_a_sign_in_is_refused
WHY      Founder 2026-12-19: the person records, and the number comes only
         from the connected model. No number is invented.
"""
from io import BytesIO
from unittest.mock import patch


def test_a_recording_is_stored_with_no_trembling_number(
        app_client, stub_verified_user, monkeypatch):
    stub_verified_user("user-1")
    monkeypatch.setattr(
        "routes.v2.mvp_recording.refusal", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "services.processing_authorization.ProcessingAuthorizationService.resolve_acquisition_principal",
        lambda self, pid, **_k: pid)
    monkeypatch.setattr(
        "services.processing_authorization.ProcessingAuthorizationService.require_current",
        lambda self, principal, **_k: {"authorized": True})
    with patch("routes.v2.mvp_recording.put_lab_audio_bytes", return_value="audio") as stored:
        response = app_client.post(
            "/v2/mvp/recordings",
            headers={"Authorization": "Bearer t"},
            data={"audio": (BytesIO(b"webm-bytes"), "take.webm")},
        )
    assert response.status_code == 201
    body = response.get_json()
    assert body["tremble_score"] is None
    assert body["recording_id"]
    stored.assert_called_once()
    assert stored.call_args.args[0].startswith("mvp/user-1/")


def test_a_recording_without_a_sign_in_is_refused(app_client):
    response = app_client.post(
        "/v2/mvp/recordings",
        data={"audio": (BytesIO(b"webm-bytes"), "take.webm")},
    )
    assert response.status_code == 401

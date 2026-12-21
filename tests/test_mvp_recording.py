"""
STORY    As a signed-in person, I want my chat recording stored, and the
         bubble and generated clip only when the AI app returns them.
OUTCOME
  O1  A signed-in recording is stored through the processing-authorization
      path. With no AI app connected, the answer has no bubble and no clip.
  O2  Without a sign-in the recording is refused.
  O3  When the AI app returns a bubble and a clip, the answer carries both.
PROVES   O1 -> test_a_recording_is_stored_with_no_trembling_number
         O2 -> test_a_recording_without_a_sign_in_is_refused
         O3 -> test_a_recording_returns_the_bubble_and_clip_from_the_ai_app
WHY      Founder 2026-12-20: speech generation comes first. This app stores
         the recording and shows only what the AI app returns.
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
    assert body["bubble"] is None
    assert body["clip_base64"] is None
    assert body["recording_id"]
    stored.assert_called_once()
    assert stored.call_args.args[0].startswith("mvp/user-1/")


def test_a_recording_returns_the_bubble_and_clip_from_the_ai_app(
        app_client, stub_verified_user, monkeypatch):
    stub_verified_user("user-1")
    monkeypatch.setenv("AI_APP_URL", "http://ai-app.test")
    monkeypatch.setattr(
        "routes.v2.mvp_recording.refusal", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "services.processing_authorization.ProcessingAuthorizationService.resolve_acquisition_principal",
        lambda self, pid, **_k: pid)
    monkeypatch.setattr(
        "services.processing_authorization.ProcessingAuthorizationService.require_current",
        lambda self, principal, **_k: {"authorized": True})
    monkeypatch.setattr(
        "services.processing_authorization.ProcessingAuthorizationService.enforced",
        False)

    class Answer:
        def raise_for_status(self):
            return None

        def json(self):
            return {"bubble": "Listen.", "clip_base64": "Y2xpcA==", "clip_type": "audio/mpeg"}

    monkeypatch.setattr("services.ai_app.httpx.post", lambda *_a, **_k: Answer())
    with patch("routes.v2.mvp_recording.put_lab_audio_bytes", return_value="audio"):
        response = app_client.post(
            "/v2/mvp/recordings",
            headers={"Authorization": "Bearer t"},
            data={"audio": (BytesIO(b"webm-bytes"), "take.webm")},
        )
    body = response.get_json()
    assert response.status_code == 201
    assert body["bubble"] == "Listen."
    assert body["clip_base64"] == "Y2xpcA=="


def test_a_recording_without_a_sign_in_is_refused(app_client):
    response = app_client.post(
        "/v2/mvp/recordings",
        data={"audio": (BytesIO(b"webm-bytes"), "take.webm")},
    )
    assert response.status_code == 401

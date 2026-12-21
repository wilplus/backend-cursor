"""
STORY    A signed-in student records in the voice chat and the job is stored.
OUTCOME
  O1  A recording is refused without a sign-in.
  O2  Only an approved sentence is offered.
  O3  The clip segments have names and no score.
  O4  Draft enrollment is offered only on the pilot path.
"""

from io import BytesIO

from voice.content import approved_sentences, enrollment_lines, practice_sentences
from voice.detect.pick import pick_one, word_stress


def test_a_recording_without_a_sign_in_is_refused(app_client):
    response = app_client.post("/v2/voice/recordings")
    assert response.status_code == 401


def test_a_signed_in_take_is_authorized_as_the_account_owner(
        app_client, stub_verified_user, monkeypatch):
    stub_verified_user("user-1", email="pilot@example.com")
    seen = {}

    class Owner:
        id = "owner-9"

    monkeypatch.setattr("routes.v2.voice_chat.voice_practice.email_allowed", lambda _email: True)
    monkeypatch.setattr("routes.v2.voice_chat.voice_practice.has_consent", lambda _user: True)
    monkeypatch.setattr("routes.v2.voice_chat.voice_practice.running_job_id", lambda _user: None)
    monkeypatch.setattr("routes.v2.voice_chat.voice_practice.turns_today", lambda _user: 0)
    monkeypatch.setattr("routes.v2.voice_chat.voice_practice.turns_this_minute", lambda _user: 0)
    monkeypatch.setattr(
        "routes.v2.voice_chat.ProjectRepository.owner_for_user",
        lambda self, user_id: Owner(),
    )

    def resolve(self, principal_id, **_kwargs):
        seen["principal"] = principal_id
        return principal_id

    monkeypatch.setattr(
        "services.processing_authorization.ProcessingAuthorizationService.resolve_acquisition_principal",
        resolve,
    )
    monkeypatch.setattr(
        "services.processing_authorization.ProcessingAuthorizationService.require_current",
        lambda self, principal, **_kwargs: {"authorized": True},
    )
    monkeypatch.setattr(
        "routes.v2.voice_chat.voice_practice.store_recording",
        lambda *_args, **_kwargs: {"job_id": "job-1", "recording_id": "rec-1"},
    )
    response = app_client.post(
        "/v2/voice/recordings",
        headers={"Authorization": "Bearer t"},
        data={"audio": (BytesIO(b"voice-bytes"), "take.webm"), "kind": "enroll"},
    )
    assert response.status_code == 201
    assert response.get_json()["job_id"] == "job-1"
    assert seen["principal"] == "owner-9"


def test_a_take_while_a_job_runs_names_that_job(
        app_client, stub_verified_user, monkeypatch):
    stub_verified_user("user-1", email="pilot@example.com")
    monkeypatch.setattr("routes.v2.voice_chat.voice_practice.email_allowed", lambda _email: True)
    monkeypatch.setattr("routes.v2.voice_chat.voice_practice.has_consent", lambda _user: True)
    monkeypatch.setattr(
        "routes.v2.voice_chat.voice_practice.running_job_id", lambda _user: "job-running"
    )
    monkeypatch.setattr(
        "routes.v2.voice_chat.ProjectRepository.owner_for_user",
        lambda self, user_id: type("Owner", (), {"id": "owner-9"})(),
    )
    monkeypatch.setattr(
        "services.processing_authorization.ProcessingAuthorizationService.resolve_acquisition_principal",
        lambda self, principal_id, **_kwargs: principal_id,
    )
    monkeypatch.setattr(
        "services.processing_authorization.ProcessingAuthorizationService.require_current",
        lambda self, principal, **_kwargs: {"authorized": True},
    )
    response = app_client.post(
        "/v2/voice/recordings",
        headers={"Authorization": "Bearer t"},
        data={"audio": (BytesIO(b"voice-bytes"), "take.webm"), "kind": "first"},
    )
    assert response.status_code == 429
    assert response.get_json()["job_id"] == "job-running"


def test_only_approved_sentences_are_offered():
    rows = approved_sentences()
    assert rows
    assert all(row["status"] == "approved" and not row.get("probe") for row in rows)
    assert rows[0]["id"] == "ws_01"


def test_the_pilot_may_see_draft_enrollment_and_nobody_else_does():
    assert enrollment_lines(include_draft=False) == []
    assert len(enrollment_lines(include_draft=True)) == 6
    drafts = [row for row in practice_sentences(include_draft=True) if row["status"] == "draft"]
    hidden = [row for row in approved_sentences() if row["status"] == "draft"]
    assert hidden == []
    assert all(not row.get("probe") for row in drafts)


def test_an_unclear_stress_margin_is_not_an_error():
    syllables = [
        {"prominence": 1.0},
        {"prominence": 0.9},
        {"prominence": 0.2},
    ]
    assert word_stress(syllables, expected_index=0) is None


def test_the_generated_line_uses_the_cloned_voice(monkeypatch):
    sent = {}

    class Response:
        content = b"audio"
        def raise_for_status(self):
            return None
        def json(self):
            return {"voice_id": "clone-1"}

    def post(url, **kwargs):
        sent["url"] = url
        sent["json"] = kwargs.get("json")
        sent["files"] = kwargs.get("files")
        return Response()

    monkeypatch.setenv("XAI_API_KEY", "test-key")
    monkeypatch.setattr("voice.grok.httpx.post", post)
    from voice.grok import create_voice, speak

    assert create_voice(b"wav-bytes") == "clone-1"
    assert sent["files"]["file"][0] == "reference.wav"
    audio = speak("A different strategy.", voice_id="clone-1", pattern="final_fall")
    assert audio == b"audio"
    assert sent["json"]["voice_id"] == "clone-1"
    assert sent["json"]["text"].endswith("<slow>strategy.</slow>")


def test_the_first_take_keeps_the_pattern_and_the_retry_moves_on():
    from services.voice_practice import next_target

    same, pattern = next_target(None, "ws_01", "final_fall", ["ws_01", "ws_02"])
    assert (same, pattern) == ("ws_01", "final_fall")
    nxt, cleared = next_target("final_fall", "ws_01", "final_fall", ["ws_01", "ws_02"])
    assert (nxt, cleared) == ("ws_02", None)


def test_the_picker_returns_one_pattern():
    picked = pick_one(
        [
            {"pattern": "word_stress", "confidence": 0.8},
            {"pattern": "final_fall", "confidence": 0.2},
        ],
        {"word_stress": 0.9, "final_fall": 0.6},
    )
    assert picked["pattern"] == "word_stress"

"""
STORY    A signed-in student records in the voice chat and the job is stored.
OUTCOME
  O1  A recording is refused without a sign-in.
  O2  Only an approved sentence is offered.
  O3  The clip segments have names and no score.
  O4  Draft words are shown to the allowlist only.
  O5  Every signed-in person gets the voice chat once the enrollment lines are approved.
  O6  The coach climbs the ladder: one thing to fix, one retry, then the next sentence.
  O7  ElevenLabs makes one reference file and its clone is always deleted.
  O8  A statement that ends low is not flagged; one that ends high is.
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

    monkeypatch.setattr("routes.v2.voice_chat.voice_practice.can_use", lambda _email: True)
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
    monkeypatch.setattr("routes.v2.voice_chat.voice_practice.can_use", lambda _email: True)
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


def test_the_chat_opens_for_everyone_once_enrollment_is_approved(
        app_client, stub_verified_user, monkeypatch):
    stub_verified_user("user-2", email="someone@example.com")
    monkeypatch.setattr("services.voice_practice.email_allowed", lambda _email: False)
    monkeypatch.setattr("services.voice_practice.approved_enrollment", lambda: [])
    closed = app_client.get("/v2/voice/pilot", headers={"Authorization": "Bearer t"})
    assert closed.get_json() == {"pilot": False}
    monkeypatch.setattr("services.voice_practice.approved_enrollment", lambda: [{"id": "en_01"}])
    opened = app_client.get("/v2/voice/pilot", headers={"Authorization": "Bearer t"})
    assert opened.get_json() == {"pilot": True}


def test_draft_coach_words_are_shown_to_the_allowlist_only():
    from services.voice_practice import coach_line

    result = {"say": "tip", "pattern": "final_fall", "word": "strategy"}
    assert coach_line(result, drafts=False) is None
    assert coach_line(result, drafts=True) == "Let your voice go down at the end, on strategy."


def test_the_reference_clone_is_deleted_even_when_reading_fails(monkeypatch):
    import httpx

    from voice import elevenlabs

    deleted = []

    class Added:
        status_code = 200
        def raise_for_status(self):
            return None
        def json(self):
            return {"voice_id": "temp-1"}

    def post(url, **_kwargs):
        if url.endswith("/voices/add"):
            return Added()
        raise httpx.ConnectError("down")

    def delete(url, **_kwargs):
        deleted.append(url)
        return type("Gone", (), {"status_code": 200})()

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr("voice.elevenlabs.httpx.post", post)
    monkeypatch.setattr("voice.elevenlabs.httpx.delete", delete)
    try:
        elevenlabs.make_reference(b"wav", "Read this.")
    except httpx.ConnectError:
        pass
    assert deleted == ["https://api.elevenlabs.io/v1/voices/temp-1"]


def test_the_reference_call_is_authorized_and_recorded(monkeypatch):
    from voice import elevenlabs

    events = []

    class Service:
        enforced = True
        def __init__(self, _db):
            pass
        def resolve_acquisition_principal(self, owner_id, **_kwargs):
            return owner_id
        def require_current(self, principal, **_kwargs):
            events.append(("checked", principal))
        def issue_provider_permit(self, **kwargs):
            events.append(("permit", kwargs["provider"]))
            return {"permit_id": "permit-1"}
        def record_provider_event(self, permit, event, **_kwargs):
            events.append((event, permit))

    monkeypatch.setattr("voice.elevenlabs.ProcessingAuthorizationService", Service)
    monkeypatch.setattr(
        "voice.elevenlabs.ProjectRepository.owner_for_user",
        lambda self, user_id: type("Owner", (), {"id": "owner-9"})(),
    )
    monkeypatch.setattr("voice.elevenlabs.make_reference", lambda sample, text: b"mp3")
    assert elevenlabs.reference_for("user-1", b"wav", "Read this.") == b"mp3"
    assert events == [
        ("checked", "owner-9"),
        ("permit", "elevenlabs"),
        ("started", "permit-1"),
        ("completed", "permit-1"),
    ]


def test_a_statement_that_ends_low_is_not_flagged_and_a_high_end_is():
    from voice.detect.pick import final_fall

    def take(end):
        # A long fall that rises in the last 30 ms (creak) must still count as falling.
        points = [{"time": i / 100, "semitones": 2.0 - i * 0.1} for i in range(40)]
        points += [{"time": 0.40 + i / 100, "semitones": end} for i in range(16)]
        points += [{"time": 0.56 + i / 100, "semitones": 4.0} for i in range(3)]
        return points

    assert final_fall(take(-4.0), statement=True) is None
    assert final_fall(take(0.5), statement=True)["pattern"] == "final_fall"


def test_the_coach_climbs_the_ladder_one_thing_at_a_time():
    from services.voice_practice import next_target

    ids = ["ws_01", "ws_02"]
    assert next_target(None, "ws_01", "final_fall", ids) == ("ws_01", "final_fall", "tip")
    assert next_target(None, "ws_01", None, ids) == ("ws_02", None, "sounds_right")
    assert next_target("final_fall", "ws_01", None, ids) == ("ws_02", None, "fixed")
    assert next_target("final_fall", "ws_01", "final_fall", ids) == ("ws_02", None, "move_on")


def test_the_picker_returns_one_pattern():
    picked = pick_one(
        [
            {"pattern": "word_stress", "confidence": 0.8},
            {"pattern": "final_fall", "confidence": 0.2},
        ],
        {"word_stress": 0.9, "final_fall": 0.6},
    )
    assert picked["pattern"] == "word_stress"

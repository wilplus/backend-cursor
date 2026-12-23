"""
STORY    A signed-in student records in the voice chat and the job is stored.
OUTCOME
  O1  A recording is refused without a sign-in.
  O2  Only an approved sentence is offered.
  O3  The clip segments have names and no score.
  O4  The approved enrollment lines and coach words are shown to everyone.
  O5  Every signed-in person gets the voice chat once the enrollment lines are approved.
  O6  The coach climbs the ladder: one thing to fix, one retry, then the next sentence.
  O7  The voice is learned once, from the person's own six readings. No outside voice company is used.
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


def test_the_approved_enrollment_is_offered_to_everyone():
    assert len(enrollment_lines(include_draft=False)) == 6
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


def test_the_coach_names_the_last_word_in_the_tip():
    from services.voice_practice import coach_line

    result = {"say": "tip", "pattern": "final_fall", "word": "strategy"}
    assert coach_line(result, drafts=False) == "Let your voice go down at the end, on strategy."
    assert coach_line({"say": "fixed"}, drafts=False) == "Yes, that's it. Next sentence."


def test_the_voice_is_learned_from_the_persons_own_six_readings(monkeypatch, tmp_path):
    import voice_worker

    stored, heard = {}, []
    row = {"user_id": "user-1", "embedding_path": None, "enrollment_paths": [f"line-{n}" for n in range(6)]}

    def join(parts, folder):
        heard.extend(part.read_bytes() for part in parts)
        return folder / "reference.wav"

    def learn(wav, dest):
        assert wav.name == "reference.wav"
        dest.write_bytes(b"voice")
        return dest

    class Table:
        def update(self, values):
            row.update(values)
            return self
        def eq(self, *_args):
            return self
        def execute(self):
            return self

    monkeypatch.setattr("voice_worker._voice_row", lambda _user: row)
    monkeypatch.setattr("voice_worker._bucket", lambda _path: "bucket")
    monkeypatch.setattr("voice_worker._read_audio", lambda recording: recording["path"].encode())
    monkeypatch.setattr("voice_worker.reference_wav", join)
    monkeypatch.setattr("voice_worker.tone.embedding", learn)
    monkeypatch.setattr("voice_worker.put_lab_audio_bytes", lambda key, data, _type: stored.update({key: data}))
    monkeypatch.setattr("voice_worker.db", type("Db", (), {"client": type("Client", (), {"table": lambda self, _name: Table()})()})())

    key = voice_worker._ensure_voice("user-1", tmp_path)
    assert heard == [f"line-{n}".encode() for n in range(6)]
    assert stored == {key: b"voice"}  # the voice alone: no file from anyone else
    assert row["embedding_path"] == key
    assert voice_worker._ensure_voice("user-1", tmp_path) == key and len(heard) == 6  # learned once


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

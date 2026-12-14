"""STORY    Assign a speaker before uploading a recording (N808).
OUTCOME
  O1  A returning speaker keeps the same split after a reload and namesakes remain separate.
  O2  Invalid choices create nothing and retry is idempotent.
PROVES   O1, O2 -> test_upload_speakers
WHY      Admin uploads must preserve the identity of the actual speaker.
"""
import io
import uuid
import wave
from types import SimpleNamespace

import numpy as np
import pytest
from flask import Flask

from tests import test_training_consent_postgres as consent

DSN = consent.DSN
db = consent.db

pytestmark = pytest.mark.skipif(not DSN, reason="disposable rehearsal only")


def _tone():
    # Entirely generated, no recording, microphone or network.
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        stream.writeframes((np.sin(np.arange(16000*6) * np.pi/50)*10000).astype("<i2").tobytes())
    return buf.getvalue()


def test_upload_speakers(db, monkeypatch):
    import auth
    from config import Config
    from routes import admin
    from routes.v2 import ai_page as route
    from services import corpus_split, training_import, coach_video_storage, db_postgres, training_import_request
    from services.recording_repository import RecordingRepository
    from services.take_repository import TakeRepository

    # Only the disposable PostgreSQL harness has the reduced upload schema.
    assert db.get_dsn_parameters()["host"].startswith("/")
    assert db.get_dsn_parameters()["dbname"] == "willab_confident_moment_upload_speakers"
    with db.cursor() as cursor:
        cursor.execute("""
          ALTER TABLE v2_sessions ALTER COLUMN arc_id DROP NOT NULL,
            ALTER COLUMN take_index DROP NOT NULL, ALTER COLUMN user_id DROP NOT NULL;
          ALTER TABLE v2_sessions ADD COLUMN IF NOT EXISTS status text,
            ADD COLUMN IF NOT EXISTS intake_context jsonb, ADD COLUMN IF NOT EXISTS presentation_duration_seconds int;
          ALTER TABLE recordings ADD COLUMN IF NOT EXISTS storage_path text,
            ADD COLUMN IF NOT EXISTS audio_url text, ADD COLUMN IF NOT EXISTS duration int,
            ADD COLUMN IF NOT EXISTS source_metadata jsonb;
          GRANT INSERT, UPDATE ON v2_sessions TO service_role;
          GRANT INSERT ON recordings TO service_role;
          GRANT SELECT, INSERT ON corpus_speaker_splits TO service_role;
        """)
    monkeypatch.setenv("DATABASE_POOLER_URL", DSN)
    monkeypatch.setenv("DB_TRANSPORT", "postgres")
    monkeypatch.setenv("PLF1_PROCESSING_AUTHORIZATION_MODE", "enforce")
    monkeypatch.setattr(db_postgres, "_pools", {})
    client = db_postgres.PgClient(None)
    founder = str(uuid.uuid4())
    objects = {}

    def row(table, ident):
        data = client.table(table).select("*").eq("id", ident).execute().data
        return data[0] if data else None
    api = SimpleNamespace(client=client, get_user_proficient_languages=lambda _: ["en"],
                          v2_get_session_by_id=lambda sid: row("v2_sessions", sid),
                          get_recording=lambda rid, **_: row("recordings", rid))
    api.takes, api.recordings = TakeRepository(api), RecordingRepository(api)
    monkeypatch.setattr(route, "db", api)
    monkeypatch.setattr("services.db.db", api)
    monkeypatch.setattr(Config, "ADMIN_EMAIL", "founder@example.invalid")
    monkeypatch.setattr(auth, "verify_supabase_token", lambda token: {"sub": founder, "email": Config.ADMIN_EMAIL})
    monkeypatch.setattr(admin, "is_admin", lambda uid: uid == founder)
    monkeypatch.setattr(coach_video_storage, "default_media_bucket", lambda: "local")
    monkeypatch.setattr(coach_video_storage, "put_coach_object_bytes",
                        lambda bucket, key, data, *args, **kw: objects.update({"s3://local/"+key: data}))
    monkeypatch.setattr(coach_video_storage, "coach_media_public_url", lambda key: None)

    def finish(prepared, *_):
        sid = prepared["session_id"]
        training_import._assign_split(api, prepared["session_context"], sid)
        api.takes.set_session_analysis_state(sid, "ready")

    monkeypatch.setattr(training_import_request, "_start_analysis", finish)
    app = Flask(__name__)
    endpoint = "/api/v2/admin/ai-page/upload"
    app.add_url_rule(endpoint, view_func=route.ai_page_upload, methods=["GET", "POST"])
    headers = {"Authorization": "Bearer synthetic"}

    def people():
        response = app.test_client().get(endpoint, headers=headers)
        assert response.status_code == 200, response.data
        return response.get_json()["speakers"]

    def upload(status=202, **fields):
        fields.setdefault("idempotency_key", str(uuid.uuid4()))
        fields["audio_file"] = (io.BytesIO(_tone()), "fixture.wav")
        res = app.test_client().post(endpoint, data=fields, headers=headers)
        assert res.status_code == status, res.data
        return res.get_json().get("session_id")

    assert app.test_client().get(endpoint).status_code in (401, 403)
    assert people() == []
    upload(400)
    upload(400, speaker_name="   ")
    upload(400, speaker_id=str(uuid.uuid4()))
    upload(400, speaker_id=str(uuid.uuid4()), speaker_name="Sam")
    assert not objects
    key = str(uuid.uuid4())
    first = upload(speaker_name="Sam", idempotency_key=key)
    original = api.v2_get_session_by_id(first)
    person, = people()
    assert person["name"] == "Sam" and person["id"] != founder
    assert upload(200, speaker_name="Sam", idempotency_key=key) == first
    upload(409, speaker_name="Other", idempotency_key=key)
    assert len(objects) == 1
    second = upload(speaker_id=person["id"])
    third = upload(speaker_name="Sam")
    assert len(objects) == 3 and len(people()) == 2
    assert api.v2_get_session_by_id(first) == original
    keys = []
    splits = []
    for sid in (first, second, third):
        session = api.v2_get_session_by_id(sid)
        assert session["source"] == "training_import"
        speaker = session["intake_context"]["admin_speaker"]
        assert speaker in people() and speaker["name"] == "Sam"
        assert corpus_split.import_speaker_key(session) == speaker["id"]
        assert api.get_recording(session["recording_id"])["source_metadata"]["speaker_label"] == speaker["id"]
        keys.append(speaker["id"])
        splits.append(corpus_split.import_split(api, sid)["split"])
    assert keys[0] == keys[1] == person["id"] != keys[2]
    assert splits[0] == splits[1]
    print("Three uploads", [s[:8] for s in keys], splits)

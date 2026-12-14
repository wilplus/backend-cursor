"""STORY    Learn from reviewed imports under separate permission (N809).
OUTCOME
  O1  A verified speaker stays on one split. Approved assisted fragments train only.
  O2  Removed, unvoiced, skipped or unauthorized material has no weight.
PROVES   O1, O2 -> test_external_fit
WHY      A saved review alone does not prove an example reached the optimizer.
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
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


def _tone(freq):
    # Entirely generated, no recording, microphone or network.
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        stream.writeframes((np.sin(np.arange(16000*39) * np.pi/freq)*10000).astype("<i2").tobytes())
    return buf.getvalue()


def test_external_fit(db, monkeypatch, tmp_path):
    from services import corpus_split, training_import
    import auth
    from config import Config
    from routes import admin
    from routes.v2 import ai_page as route
    from scripts import train_tremble as trainer
    from services import ai_page, audio_metrics, coach_video_storage, db_postgres, training_import_request
    from services.recording_repository import RecordingRepository
    from services.take_repository import TakeRepository

    # Only the disposable PostgreSQL harness has the reduced upload schema.
    assert db.get_dsn_parameters()["dbname"].startswith("willab_confident_moment_")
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
        """)
        cursor.execute("GRANT SELECT, INSERT ON corpus_speaker_splits TO service_role")
    monkeypatch.setenv("DATABASE_POOLER_URL", DSN)
    monkeypatch.setenv("DB_TRANSPORT", "postgres")
    monkeypatch.setenv("PLF1_PROCESSING_AUTHORIZATION_MODE", "enforce")
    monkeypatch.setattr(db_postgres, "_pools", {})
    client = db_postgres.PgClient(None)
    founder = str(uuid.uuid4())
    objects, clips = {}, [
        dict(id=mid, start_offset_ms=start, duration_ms=length)
        for mid, start, length in [("steady", 0, 3000), ("manual", 3000, 3000),
                                   ("a", 6000, 15000), ("b", 21000, 15000), ("extra", 36000, 3000)]
    ]
    def row(table, ident):
        data = client.table(table).select("*").eq("id", ident).execute().data
        return data[0] if data else None
    fixtures = set()
    api = SimpleNamespace(client=client, get_user_proficient_languages=lambda _: ["en"],
                          v2_get_session_by_id=lambda sid: row("v2_sessions", sid) if sid in fixtures else None,
                          get_recording=lambda rid, **_: row("recordings", rid),
                          get_snippets_by_session=lambda *_a, **_kw: clips)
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
    # Replace the asynchronous vendor transcription with known fixture words and times.
    def finish(prepared, *_):
        sid = prepared["session_id"]
        training_import._assign_split(api, prepared["session_context"], sid)
        api.takes.set_session_analysis_state(sid, "ready")
    monkeypatch.setattr(training_import_request, "_start_analysis", finish)
    words = [dict(text="again", start_ms=t, end_ms=t+800)
             for t in (6100, 10100, 15100, 21100, 25100, 30100, 36100)]
    monkeypatch.setattr(ai_page, "_timings", lambda *_: words)
    monkeypatch.setattr(ai_page, "_playback", lambda *_: (None, 39000))
    monkeypatch.setattr(ai_page, "_keep_causes", lambda *_: None)
    monkeypatch.setattr(ai_page.cause_picker_vv, "stored_moment_ids", lambda *_: set())
    monkeypatch.setattr(ai_page.pitch_review, "review_order", lambda _, moments: moments)
    monkeypatch.setattr(ai_page.tremble_detector, "order", lambda found, _: found)
    monkeypatch.setattr(ai_page, "_ready_takes", lambda _: [])
    monkeypatch.setattr(trainer.vv_suite, "_recording_pcm", lambda ref: audio_metrics.decode_audio_to_pcm(objects[ref]))
    def contour(signal):
        assert len(signal) == 39*16000
        t = np.arange(len(signal)//160)/100
        return 160 + (t >= 3.2)*9*np.sin(12*np.pi*t), np.ones(len(t))
    monkeypatch.setattr(trainer.detector, "contour", contour)
    app = Flask(__name__)
    endpoint = "/api/v2/admin/ai-page/"
    app.add_url_rule(endpoint + "<recording_id>", view_func=route.ai_page_recording, methods=["GET", "POST"])
    app.add_url_rule(endpoint + "upload", view_func=route.ai_page_upload, methods=["POST"])
    http = app.test_client()
    headers = {"Authorization": "Bearer synthetic"}

    def fetch(sid):
        response = http.get(endpoint+sid, headers=headers)
        assert response.status_code == 200, response.data
        return {r["id"]: r for r in response.get_json()["moments"]}

    def upload(split="train", speaker=None):
        while True:
            form = {"idempotency_key": str(uuid.uuid4())}
            form.update({"speaker_id": speaker} if speaker else {"speaker_name": "Test"})
            voice = ai_page._upload_identity(api, founder, form)[0]["id"]
            if corpus_split.corpus_split(voice) == split:
                break
        form["audio_file"] = (io.BytesIO(_tone(50+len(fixtures))), "fixture.wav")
        res = http.post(endpoint+"upload", data=form, headers=headers)
        assert res.status_code == 202, res.data
        sid = res.get_json()["session_id"]
        fixtures.add(sid)
        assert row("v2_sessions", sid)["source"] == "training_import"
        assert len(fetch(sid)) == len(clips)
        return sid

    def post(sid, mid, **fields):
        res = http.post(endpoint+sid, json=dict(moment_id=mid, **fields), headers=headers)
        assert res.status_code == 200, res.data
        return res.get_json()

    rights = tmp_path / "rights.json"
    ledger = dict(grants=[], withdrawn_speakers=[])
    def save():
        rights.write_text(json.dumps(ledger))
        rights.chmod(0o600)
    save()

    def status(sid, mid):
        result = trainer.eligibility.check(api, sid, rights)
        return result.get(mid, result)

    def grant(sid):
        def digest(value):
            return hashlib.sha256(value.encode()).hexdigest()
        session = row("v2_sessions", sid)
        ctx = session["intake_context"]
        speaker = ctx["admin_speaker"]["id"]
        now = datetime.now(timezone.utc)
        ledger["grants"].append(dict(session_id=sid, recording_id=session["recording_id"],
            speaker_id=speaker, verified_by=founder, identity_sha256=digest(speaker),
            evidence_sha256=digest(sid), upload_sha256=ctx["upload_sha256"],
            purpose="tremble_training_and_evaluation", withdrawn=False,
            verified_at=now.isoformat(), expires_at=(now+timedelta(days=1)).isoformat()))
        save()
        return speaker

    def manual(sid):
        post(sid, "steady", action="listen", trembling="no")
        post(sid, "steady", trembling="no", review=dict(choices={}, complete=False))
        plan = post(sid, "manual", action="listen", trembling="yes", mark=dict(start_ms=3200, end_ms=4000))
        assert not plan["ranges"]
        part = dict(plan["mark"], cause="hard_word", kind="skip", comment="")
        post(sid, "manual", action="confirm_cause", fragments=[part], current=part["id"],
             review=dict(choices={}, complete=False))
        final = dict(trembling="yes", fragments=[part], review=dict(choices={}, complete=True))
        post(sid, "manual", **final)
        assert fetch(sid)["manual"]["fragments"][0]["id"] == part["id"]
        post(sid, "manual", **final)
        return part

    def assisted(sid, mid, count):
        plan = post(sid, mid, action="listen", trembling="yes")
        assert len(plan["ranges"]) == 3
        parts = [dict(r, id=mid+str(i), cause="hard_word", comment="", kind="skip")
                 for i, r in enumerate(plan["ranges"][:count], 1)]
        choices = {r["id"]: parts[i]["id"] if i < count else "skip" for i, r in enumerate(plan["ranges"])}
        post(sid, mid, trembling="yes", fragments=parts, review=dict(choices=choices, complete=True))
        assert fetch(sid)[mid]["review"]["complete"] == (count == 3)
        return parts

    sid = upload()
    part = manual(sid)
    assert status(sid, "manual")["status"] == "check_permissions_identity_registration_or_split"
    assert not list(trainer.dataset(api, rights=rights))
    speaker = grant(sid)
    assert status(sid, "manual")["status"] == "train_pending_audio"
    with pytest.raises(ValueError, match="held-out"):
        trainer.train_recorded(api, rights)
    second = upload(speaker=speaker)
    confirmed = assisted(second, "a", 3) + assisted(second, "b", 2)
    assert status(second, "b")["status"] == "check_permissions_identity_registration_or_split"
    assert grant(second) == speaker  # A pre-existing upload with reviews, no re-upload.
    assert status(second, "b")["excluded"] == [{"id": "p3", "reason": "skip"}]
    test = upload("test")
    held = grant(test)
    ctx = row("v2_sessions", test)["intake_context"]
    manual(test)
    assisted(test, "a", 3)
    assert status(test, "manual")["status"] == "test_pending_audio"
    assert status(test, "a")["status"] == "assisted_holdout"
    data = list(trainer.dataset(api, rights=rights))
    assert sorted((split, key, len(group)) for split, key, group in data) == [
        ("test", held, 2), ("train", speaker, 2), ("train", speaker, 2)]
    import sys
    output = tmp_path / "model.json"
    receipts = tmp_path / "model.receipts.json"
    monkeypatch.setattr(trainer.detector, "checkpoint", lambda: None)
    monkeypatch.setattr(sys, "argv", ["train_tremble", "--rights", str(rights), "--check", sid])
    trainer.main()
    assert not output.exists() and not receipts.exists()
    monkeypatch.setattr(sys, "argv", ["train_tremble", str(output), "--rights", str(rights)])
    trainer.main()
    model, report = json.loads(output.read_text()), json.loads(receipts.read_text())
    assert report["model_sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    assert not (output.stat().st_mode | receipts.stat().st_mode) & 0o077
    with pytest.raises(FileExistsError):
        trainer.main()
    run_id = report["run_id"]
    assert model["training_speakers"] == 1 and model["evaluation"]["speakers"] == 1
    assert not model["validated"] and np.linalg.norm(model["weights"]) > 0
    assert all(r["run_id"] == run_id for r in report["receipts"])
    assert status(test, "manual")["status"] == "test_pending_audio"
    assert status(second, "b")["fragments"] == ["b1", "b2"]
    windows = [w for r in report["receipts"] for w in r["windows"]]
    assert len(windows) == 116 and sum(w["weight"] for w in windows) == pytest.approx(1)
    assert sum(w["target"] == 0 for w in windows) == 50
    for p in [part, *confirmed]:
        used = [w for w in windows if w["fragment"] == p["id"]]
        assert len(used) == 11 and all(w["weight"] > 0 and w["target"] == 1 and
            p["start_ms"] <= w["start_ms"] < w["end_ms"] <= p["end_ms"] for w in used)
        assert all(w["provenance"] == ("independent" if p == part else "assisted") for w in used)
        print("proof", run_id, p["id"], p["start_ms"], p["end_ms"], len(used), sum(w["weight"] for w in used))

    # A second manual fragment added after the initial listen has no receipt.
    # Only the independently committed first range survives.
    post(sid, "manual", trembling="yes", fragments=[part, dict(part, id="added", start_ms=4100, end_ms=4900)],
         review=dict(choices={}, complete=True))
    assert status(sid, "manual")["excluded"] == [{"id": "added", "reason": "unverified"}]
    manual_group = next(g for split, _, g in trainer.dataset(api, rights=rights) if split == "train" and g[0][0] == 0)
    assert len(manual_group[1][1]) == 11

    assert not list(trainer.dataset(api))
    rights.chmod(0o644)
    with pytest.raises(ValueError, match="private rights"):
        list(trainer.dataset(api, rights=rights))
    save()

    # When every frame is unvoiced, even both classes on paper cannot fit.
    with monkeypatch.context() as m:
        m.setattr(trainer.detector, "contour", lambda _: (np.ones(3900), np.zeros(3900)))
        assert not list(trainer.dataset(api, rights=rights))
        with pytest.raises(ValueError, match="Both Yes"):
            trainer.train_recorded(api, rights)

    # Losing current authorization between extraction and fit cancels the run.
    with monkeypatch.context() as m:
        original = trainer.dataset
        def withdraw_after_read(*args, **kwargs):
            yield from original(*args, **kwargs)
            assert api.takes.set_session_intake_context(test, {"archived_at": "2026-12-14"})
        m.setattr(trainer, "dataset", withdraw_after_read)
        with pytest.raises(ValueError, match="authority changed"):
            trainer.train_recorded(api, rights)
        assert api.takes.set_session_intake_context(test, ctx)

    # Supersession removes the old manual interval and the adjusted proposal.
    # Rejection and absence never count as a steady reference or a positive.
    post(sid, "manual", trembling="yes", fragments=[dict(part, end_ms=3900)],
         review=dict(choices={}, complete=True))
    assert status(sid, "manual")["status"] == "changed"
    post(second, "a", trembling="yes", fragments=[dict(confirmed[0], end_ms=6800)],
         review=dict(choices={"p1": "a1", "p2": "reject"}, complete=False))
    result = status(second, "a")
    assert result["status"] == "unconfirmed"
    assert [r["reason"] for r in result["excluded"]] == ["adjusted", "reject", "unseen"]
    _, next_id = trainer.train_recorded(api, rights)
    latest = [w for r in next_id["receipts"] for w in r["windows"]]
    assert len(latest) == 72 and {w["fragment"] for w in latest} == {None, "b1", "b2"}
    print("proof corrected", next_id["run_id"], "22 assisted, 50 No, changed manual 0, adjusted/rejected/unseen 0")
    post(second, "b", trembling="skip")
    assert status(second, "b")["status"] == "skipped"
    assert not any(len(g) > 1 for split, _, g in trainer.dataset(api, rights=rights) if split == "train")
    with pytest.raises(ValueError, match="Both Yes"):
        trainer.train_recorded(api, rights)

    # Current access follows the recording and the speaker across files.
    def no_held():
        assert not any(split == "test" for split, _, _ in trainer.dataset(api, rights=rights))
    assert api.takes.set_session_intake_context(test, {"archived_at": "2026-12-14"})
    no_held()
    assert api.takes.set_session_intake_context(test, ctx)
    assert status(test, "manual")["status"] == "test_pending_audio"
    last = ledger["grants"][-1]
    for field, value in [("expires_at", last["verified_at"]), ("recording_id", str(uuid.uuid4())),
                         ("speaker_id", str(uuid.uuid4())), ("upload_sha256", "0"*64)]:
        before = last[field]
        last[field] = value
        save()
        no_held()
        last[field] = before
    with monkeypatch.context() as m:
        m.setattr(corpus_split, "read_speaker_split", lambda *_: None)
        assert not list(trainer.dataset(api, rights=rights))
    last["withdrawn"] = True
    save()
    no_held()
    ledger["withdrawn_speakers"].append(speaker)
    save()
    assert not list(trainer.dataset(api, rights=rights))
    assert status(sid, "steady")["status"] == status(second, "a")["status"] == "check_permissions_identity_registration_or_split"

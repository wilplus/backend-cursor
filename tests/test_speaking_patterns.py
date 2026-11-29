"""
STORY: The founder labels exact examples from Takes and Training Corpus in one private pattern library.
OUTCOME: Hear the clip before seeing cues, preserve multiple observations and save each match independently of retry outcomes.
PROVES: test_labels_stay_blind_until_saved, test_error_and_praise_can_coexist_with_distinct_matches,
    test_pattern_routes_require_founder, test_source_gate_rechecks_exact_cohort_and_language,
    test_removed_sources_are_hidden_from_the_library, test_corpus_observation_cannot_store_a_retry,
    test_a_shaped_fix_keeps_its_words_pace_and_pauses, test_the_rewrite_is_the_kept_one_else_made_once,
    test_an_acted_mistake_goes_through_the_import_lane_with_its_state_and_name,
    test_acted_clips_are_only_the_founders_and_never_a_coach_queue (N708 Act it),
    test_the_correct_version_is_paired_with_its_error (N709),
    test_the_corpus_batch_picker_is_gone_and_a_moment_is_accepted_only_after_it_is_played (N722),
    test_the_acted_poll_reads_the_stored_suite_and_does_not_measure,
    test_one_acted_recording_answers_with_its_words_and_suite,
    test_the_founder_keeps_one_moment_of_a_longer_acted_take (N711),
    test_the_exact_played_after_can_be_reopened_without_generation,
    test_a_voice_direction_uses_the_acted_recordings_authorized_elevenlabs_playback (N723).
"""
from unittest.mock import Mock, patch

import pytest
from flask import Flask

from services import speaking_patterns
from services.refusal import Refusal

TAKE = "00000000-0000-4000-8000-000000000010"
SNIP = "00000000-0000-4000-8000-000000000020"
EXAMPLE = "00000000-0000-4000-8000-000000000030"
MOMENT = {"id": SNIP, "duration_ms": 5000, "metrics": {"wpm": 176, "private_read": 30}}
PATH = f"/v2/user/speaking-patterns/corpus/{TAKE}/{SNIP}"
OBSERVATION = {"kind": "error", "pattern": "Rushed ending", "start_ms": 3500, "end_ms": 5000, "note": "Last phrase."}


@pytest.fixture()
def client():
    import auth
    from routes.v2 import register_domains
    from routes.v2.blueprint import v2_bp

    register_domains()
    app = Flask(__name__)
    app.register_blueprint(v2_bp, url_prefix="/v2")
    with (patch.object(auth, "verify_supabase_token", return_value={"sub": "curator", "email": "curator@example.com"}),
          patch("routes.admin._token_email", return_value="curator@example.com"),
          patch("routes.admin.is_founder_email", return_value=True),
          patch("routes.admin.is_admin", return_value=True)):
        yield app.test_client()


def test_labels_stay_blind_until_saved():
    database = Mock()
    query = database.client.table.return_value.select.return_value
    query.eq.return_value = query
    query.order.return_value = query
    response = query.execute
    response.return_value.data = []
    assert speaking_patterns.clip_examples(database, "curator", "corpus", TAKE, MOMENT)["cues"] == {}
    response.return_value.data = [OBSERVATION]
    assert speaking_patterns.clip_examples(database, "curator", "corpus", TAKE, MOMENT)["cues"] == {"wpm": 176}


def test_error_and_praise_can_coexist_with_distinct_matches():
    database = Mock()
    praise = {"kind": "praise", "pattern": "Clear, concise point", "start_ms": 0, "end_ms": 3500}
    for observation in (OBSERVATION, praise):
        speaking_patterns.save_observation(database, "curator", "corpus", TAKE, MOMENT, observation)
    inserts = [call.args[0] for call in database.client.table.return_value.insert.call_args_list]
    assert [(row["kind"], row["start_ms"], row["end_ms"]) for row in inserts] == [
        ("error", 3500, 5000), ("praise", 0, 3500),
    ]
    assert all(row["snippet_id"] == SNIP and row["source"] == "corpus" for row in inserts)
    sniper = {"tool": "sniper", "name": "Slow the ending", "status": "draft"}
    sniper["values"] = {"pause_ms": 500}
    assert speaking_patterns.intervention({"intervention": sniper}, "error")["values"] == {"pause_ms": 500}
    with pytest.raises(Refusal, match="INVALID_MATCH"):
        speaking_patterns.intervention({"intervention": {**sniper, "values": {"pause_ms": -1}}}, "error")
    with pytest.raises(Refusal, match="INVALID_MATCH"):
        speaking_patterns.intervention({"intervention": sniper}, "praise")
    playback = {"tool": "play_strength", "name": "Listen to that point", "status": "approved"}
    assert speaking_patterns.intervention({"intervention": playback}, "praise")["status"] == "approved"


def test_pattern_routes_require_founder(client):
    headers = {"Authorization": "Bearer test"}
    assert client.get(PATH).status_code == 401
    with patch("routes.admin.is_founder_email", return_value=False):
        assert client.get(PATH, headers=headers).status_code == 403
        assert client.get("/v2/user/speaking-patterns", headers=headers).status_code == 403


def test_source_gate_rechecks_exact_cohort_and_language(client):
    imported = {"id": TAKE, "intake_context": {}}
    headers = {"Authorization": "Bearer test"}
    from routes.v2 import speaking_patterns as routes
    with (patch.object(routes, "queued_corpus_clip", return_value=(MOMENT, imported)) as clip,
          patch("services.acted_examples.acted_clip", return_value=None),
          patch("routes.v2.coach._rater_language_outcome", return_value=("matched", "pl")) as language,
          patch.object(speaking_patterns, "clip_examples", return_value={"examples": [], "cues": {}}) as load):
        assert client.get(PATH, headers=headers).status_code == 200
        imported["intake_context"]["archived_at"] = "2026-11-25"
        assert client.get(PATH, headers=headers).status_code == 404
        imported["intake_context"].clear()
        assert client.get(PATH.replace(TAKE, EXAMPLE), headers=headers).status_code == 404
        language.return_value = ("mismatch", "en")
        assert client.get(PATH, headers=headers).status_code == 404
        clip.return_value = (None, None)
        assert client.get(PATH, headers=headers).status_code == 404
        load.assert_called_once()


def test_removed_sources_are_hidden_from_the_library(client):
    from routes.v2 import speaking_patterns as routes
    from services.speaking_patterns import PAGE_SIZE
    row = {"source": "corpus", "session_id": TAKE, "snippet_id": SNIP}
    with (patch.object(speaking_patterns, "page", return_value=[row] * PAGE_SIZE),
          patch.object(routes, "_source_moment", side_effect=Refusal("NOT_FOUND", status=404)) as authorize):
        response = client.get("/v2/user/speaking-patterns", headers={"Authorization": "Bearer test"})
        assert response.get_json() == {"examples": [], "next_offset": PAGE_SIZE}
        assert authorize.call_count == 1
        assert response.headers["Cache-Control"] == "private, no-store"


def test_corpus_observation_cannot_store_a_retry(client):
    from routes.v2 import speaking_patterns as routes
    with patch.object(routes, "_source_moment", return_value=MOMENT):
        response = client.post(PATH, headers={"Authorization": "Bearer test"},
                               json={**OBSERVATION, "retry_cues": {"wpm": 123}})
        assert response.status_code == 400
    with pytest.raises(Refusal, match="INVALID_MATCH"):
        speaking_patterns.intervention({"intervention": {"retry_outcome": "improved"}}, "error")


def test_a_shaped_fix_keeps_its_words_pace_and_pauses():
    sniper = {"tool": "sniper", "name": "Sniper", "status": "approved", "marks": {"speed": 0.8, "pauses": [4, 2, 4]}}
    assert speaking_patterns.intervention({"intervention": sniper}, "error")["marks"] == {"speed": 0.8, "pauses": [2, 4]}
    for bad in ({"speed": 3}, {"pauses": [-1]}, {"pauses": list(range(40))}, {"tempo": 1}):
        with pytest.raises(Refusal, match="INVALID_MATCH"):
            speaking_patterns.intervention({"intervention": {**sniper, "marks": bad}}, "error")
    rewrite = {"tool": "rewrite", "name": "Rephrase", "status": "approved",
               "text": "We start in March.", "suggested": "We begin in March."}
    kept = speaking_patterns.intervention({"intervention": rewrite}, "error")
    assert (kept["text"], kept["suggested"]) == ("We start in March.", "We begin in March.")


def test_the_rewrite_is_the_kept_one_else_made_once():
    clip = {"transcript": "um so we start maybe in March", "say_it_stronger": {"rewrite_your_voice": "We start in March."}}
    with patch("services.say_it_stronger.generate_say_it_stronger") as made:
        assert speaking_patterns.rewrite_for(clip) == "We start in March."
        made.assert_not_called()
        made.return_value = {"rewrite_your_voice": "So we start in March."}
        assert speaking_patterns.rewrite_for({"transcript": "um so we start in March"}) == "So we start in March."
        assert speaking_patterns.rewrite_for({"transcript": "  "}) is None
        assert made.call_count == 1


ACTED = {"id": TAKE, "source": "training_import", "user_id": "curator", "analysis_state": "ready",
         "intake_context": {"topic": "Rushing", "language": "pl", "acted": {"state": "tense", "pattern": "Rushing"}}}


def test_an_acted_mistake_goes_through_the_import_lane_with_its_state_and_name(client):
    headers = {"Authorization": "Bearer test"}
    from io import BytesIO
    with patch("services.training_import_request.start_training_import",
               return_value=({"ok": True, "status": "processing", "session_id": TAKE}, 202)) as start:
        form = {"state": "tense", "pattern": " Rushing ", "language": "pl",
                "audio_file": (BytesIO(b"voice"), "mistake.webm")}
        response = client.post("/v2/user/speaking-patterns/acted", headers=headers, data=form,
                               content_type="multipart/form-data")
        assert response.status_code == 202
        kwargs = start.call_args.kwargs
        assert kwargs["topic"] == "Rushing" and kwargs["language"] == "pl"
        assert kwargs["acted"] == {"state": "tense", "role": "error", "pattern": "Rushing", "kind": "error"}
        assert kwargs["uploader_id"] == "curator"
        bad = {**form, "state": "calm", "audio_file": (BytesIO(b"voice"), "mistake.webm")}
        assert client.post("/v2/user/speaking-patterns/acted", headers=headers, data=bad,
                           content_type="multipart/form-data").status_code == 400
        assert start.call_count == 1


def test_acted_clips_are_only_the_founders_and_never_a_coach_queue(client):
    from services import acted_examples
    from services.training_import_setup import setup_complete
    assert setup_complete({"topic": "Rushing", "language": "pl"}) is True
    assert setup_complete(ACTED["intake_context"]) is False
    database = Mock()
    database.get_snippet_by_id.return_value = {**MOMENT, "session_id": TAKE, "transcript": "We start in March."}
    database.v2_get_session_by_id.return_value = ACTED
    assert acted_examples.acted_clip(database, "curator", TAKE, SNIP)["id"] == SNIP
    assert acted_examples.acted_clip(database, "someone-else", TAKE, SNIP) is None
    database.v2_get_session_by_id.return_value = {**ACTED, "intake_context": {"topic": "Talk", "language": "pl"}}
    assert acted_examples.acted_clip(database, "curator", TAKE, SNIP) is None
    stored = {**database.get_snippet_by_id.return_value, "metrics": {"wpm": 176, "vv": {"version": "vv-1"}}}
    # Exercise the real list projection: PostgREST returns only selected
    # fields. The acted ownership check needs source even on a filtered list.
    from services.take_repository import TakeRepository

    database.takes = TakeRepository(database)
    query = Mock()
    database.client.table.return_value = query

    def select(columns):
        selected = (column.strip() for column in columns.split(","))
        query.execute.return_value.data = [{key: ACTED[key] for key in selected if key in ACTED}]
        return query

    query.select.side_effect = select
    query.eq.return_value = query
    query.order.return_value = query
    query.range.return_value = query
    database.get_snippets_by_session.return_value = [stored]
    with (patch("services.corpus_coach_queue.playback_body", return_value={"url": "https://audio"}),
          patch("services.vv_suite.for_clip") as measure):
        listed = acted_examples.listing(database, "curator")
    assert measure.call_count == 0
    assert listed["names"] == ["Rushing"]
    assert listed["recordings"][0]["clips"] == [{"snippet_id": SNIP, "words": "We start in March.",
                                                 "duration_ms": 5000, "start_offset_ms": 0, "src": "https://audio",
                                                 "vv": {"version": "vv-1"}}]
    assert listed["recordings"][0]["role"] == "error"
    assert listed["recordings"][0]["vv"] is True
    headers = {"Authorization": "Bearer test"}
    from routes.v2 import speaking_patterns as routes
    with (patch.object(routes, "queued_corpus_clip", return_value=(None, None)),
          patch.object(acted_examples, "acted_clip", return_value=MOMENT),
          patch.object(speaking_patterns, "clip_examples", return_value={"examples": [], "cues": {}})):
        assert client.get(PATH, headers=headers).status_code == 200


def test_the_acted_poll_reads_the_stored_suite_and_does_not_measure():
    """The poll that ends "Writing out your words…" must answer without Praat.
    A recording still being written out comes back as processing, with no
    clips and no measurement. The words are marked ready first; the suite is
    measured after, and a measure that fails does not stop the recording."""
    from services import acted_examples, training_import
    database = Mock()
    processing = {**ACTED, "analysis_state": "processing"}
    database.takes.list_training_import_sessions.return_value = [processing]
    with patch("services.vv_suite.for_clip") as measure, \
         patch("services.vv_suite.for_clips") as measured:
        listed = acted_examples.listing(database, "curator")
        assert measure.call_count == 0 and measured.call_count == 0
        assert listed["recordings"][0]["status"] == "processing"
        assert listed["recordings"][0]["clips"] == []
        database.get_snippets_by_session.return_value = [{"id": SNIP, "duration_ms": 4000}]
        acted_examples.remember_suite(database, TAKE, {"language": "en"})
        assert measured.call_count == 0
        measured.side_effect = RuntimeError("praat")
        acted_examples.remember_suite(
            database, TAKE, {"language": "pl", "acted": {"role": "error", "pattern": "Rushing"}})
        assert measured.call_count == 1
    order: list[str] = []
    database.takes.set_session_analysis_state.side_effect = lambda _sid, state, error=None: order.append(state)
    prepared = {"session_id": TAKE, "arc_id": TAKE, "recording_id": TAKE, "stages": ["confidence"],
                "user_id": "curator", "session_context": {"language": "pl", "acted": {"role": "error"}}}
    seen: dict = {}

    def _measure(*_a, **kwargs):
        order.append("measure")
        seen["audio"] = kwargs.get("audio")

    def _spot(*_a, **_k):
        order.append("spot")
        return None

    with (patch("services.lab_recording.process_lab_recording", return_value={"snippets": [{"id": SNIP}]}),
          patch("services.acted_examples.remember_suite", side_effect=_measure),
          patch("services.training_import._spot", side_effect=_spot)):
        out = training_import.run_training_import_analysis(
            prepared=prepared, audio_bytes=b"x", filename="m.webm", database=database, queue_per_band=1)
    assert out["ok"] is True
    assert order.index("ready") < order.index("measure")
    assert order.index("ready") < order.index("spot")
    assert seen["audio"] == b"x"


def test_one_acted_recording_answers_with_its_words_and_suite(client):
    """The writing-out screen asks after this recording only. Both the
    mistake and the right way come back with the stored words and suite,
    and nothing is measured to answer."""
    from services import acted_examples
    database = Mock()
    stored = {**MOMENT, "session_id": TAKE, "transcript": "We start in March.",
              "metrics": {"vv": {"version": "vv-1", "verbal": {"words": 4}}}}
    headers = {"Authorization": "Bearer test"}

    def answer(role):
        database.v2_get_session_by_id.return_value = {
            **ACTED, "analysis_state": "ready",
            "intake_context": {"acted": {"state": "tense", "pattern": "Rushing", "role": role,
                                         **({"pair_of": TAKE} if role == "correct" else {})}},
        }
        database.get_snippets_by_session.return_value = [stored]
        with (patch("routes.v2.speaking_patterns.db", database),
              patch("services.corpus_coach_queue.playback_body", return_value={"url": "https://audio"}),
              patch("services.vv_suite.for_clip") as measure,
              patch("services.vv_suite.for_clips") as measured,
              patch("services.vv_suite.store_signal") as stored_now):
            body = client.get(f"/v2/user/speaking-patterns/acted/{TAKE}", headers=headers)
        assert measure.call_count == measured.call_count == stored_now.call_count == 0
        assert database.takes.list_training_import_sessions.call_count == 0
        got = body.get_json()
        assert body.status_code == 200
        assert got["role"] == role
        assert got["status"] == "ready"
        assert got["clips"] == [{"snippet_id": SNIP, "words": "We start in March.",
                                 "duration_ms": 5000, "start_offset_ms": 0, "src": "https://audio",
                                 "vv": {"version": "vv-1", "verbal": {"words": 4}}}]
        return got

    answer("error")
    correct = answer("correct")
    assert correct["pair_of"] == TAKE
    database.v2_get_session_by_id.return_value = {**ACTED, "user_id": "someone-else"}
    try:
        acted_examples.one(database, "curator", TAKE)
    except Exception as error:
        assert getattr(error, "status", None) == 404
    else:
        raise AssertionError("another founder's recording was read")


def test_the_founder_keeps_one_moment_of_a_longer_acted_take(client):
    from services import acted_examples
    database = Mock()
    database.v2_get_session_by_id.return_value = ACTED
    database.get_snippet_by_id.return_value = {**MOMENT, "session_id": TAKE}
    database.takes.set_session_intake_context.return_value = True
    headers = {"Authorization": "Bearer test"}
    with patch("routes.v2.speaking_patterns.db", database):
        kept = client.post("/v2/user/speaking-patterns/acted/choice", headers=headers,
                           json={"session_id": TAKE, "snippet_id": SNIP})
        assert kept.status_code == 200
        assert kept.get_json()["snippet_id"] == SNIP
        stored = database.takes.set_session_intake_context.call_args.args[1]["acted"]["snippet_id"]
        assert stored == SNIP
        missing = client.post("/v2/user/speaking-patterns/acted/choice", headers=headers,
                              json={"session_id": "nope", "snippet_id": SNIP})
        assert missing.status_code == 400
    database.v2_get_session_by_id.return_value = {**ACTED, "user_id": "someone-else"}
    try:
        acted_examples.choose(database, "curator", TAKE, SNIP)
    except Exception as error:
        assert getattr(error, "status", None) == 404
    else:
        raise AssertionError("another founder's moment was kept")


def test_the_correct_version_is_paired_with_its_error(client):
    def client_post(headers, form):
        return client.post("/v2/user/speaking-patterns/acted", headers=headers, data=form,
                           content_type="multipart/form-data")
    from io import BytesIO
    headers = {"Authorization": "Bearer test"}
    database = Mock()
    database.v2_get_session_by_id.return_value = ACTED
    with (patch("routes.v2.speaking_patterns.db", database),
          patch("services.training_import_request.start_training_import",
                return_value=({"ok": True, "status": "processing", "session_id": "c1"}, 202)) as start):
        form = {"state": "tense", "role": "correct", "pair_of": TAKE, "language": "pl",
                "audio_file": (BytesIO(b"voice"), "right.webm")}
        assert client_post(headers, form).status_code == 202
        assert start.call_args.kwargs["acted"] == {"state": "tense", "role": "correct",
                                                    "pattern": "Rushing", "pair_of": TAKE, "kind": "error"}
        database.v2_get_session_by_id.return_value = {**ACTED, "user_id": "someone-else"}
        form["audio_file"] = (BytesIO(b"voice"), "right.webm")
        assert client_post(headers, form).status_code == 400
        assert start.call_count == 1


def test_the_corpus_batch_picker_is_gone_and_a_moment_is_accepted_only_after_it_is_played(client):
    headers = {"Authorization": "Bearer test"}
    assert client.get(f"/v2/user/speaking-patterns/corpus/{TAKE}/suggestions", headers=headers).status_code == 404
    database = Mock()
    database.v2_get_session_by_id.return_value = ACTED
    database.takes.set_session_intake_context.return_value = True
    path = f"/v2/user/speaking-patterns/acted/{TAKE}/moment"
    with (patch("routes.v2.speaking_patterns.db", database),
          patch("services.acted_examples.one", return_value={"session_id": TAKE, "accepted": True})):
        early = client.post(path, headers=headers, json={"action": "accept"})
        assert early.status_code == 400
        kept = client.post(path, headers=headers, json={"action": "accept", "played": True})
        assert kept.status_code == 400
        database.takes.set_session_intake_context.assert_not_called()


def test_the_exact_played_after_can_be_reopened_without_generation(client):
    from hashlib import sha256
    from services import acted_after

    headers = {"Authorization": "Bearer test"}
    database = Mock()
    database.v2_get_session_by_id.return_value = ACTED
    database.get_snippet_by_id.return_value = {**MOMENT, "session_id": TAKE}
    database.client.rpc.return_value.execute.return_value.data = True
    query = database.client.table.return_value.select.return_value
    query.eq.return_value = query
    query.limit.return_value = query
    query.execute.return_value.data = [{"training_after": {
        "snippet_id": SNIP, "line": "We start.", "audio": "AQID",
    }}]
    path = f"/v2/user/speaking-patterns/acted/{TAKE}/moment"

    with (patch("routes.v2.speaking_patterns.db", database),
          patch("services.acted_after.Config.SUPABASE_JWT_SECRET", "test-secret"),
          patch("services.acted_examples.one", return_value={"session_id": TAKE, "accepted": True}),
          patch("services.intervention_vv.for_clip") as generate):
        reviewed = acted_after.preview({"line": "We start.", "audio": "AQID"}, "curator", TAKE, SNIP, 0)
        body = {"action": "accept", "played": True, "preview": reviewed}
        tampered = client.post(path, headers=headers, json={
            **body, "preview": {**reviewed, "audio": "AAAA"},
        })
        assert tampered.status_code == 400
        database.client.rpc.assert_not_called()
        assert client.post(path, headers=headers, json=body).status_code == 200
        database.client.rpc.assert_called_once_with("save_training_accepted_after", {
            "p_session": TAKE, "p_owner": "curator", "p_snippet": SNIP,
            "p_line": "We start.", "p_audio": "AQID", "p_revision": 0,
            "p_receipt_sha256": sha256(reviewed["receipt"].encode()).hexdigest(),
        })
        loaded = client.post(path, headers=headers, json={
            "action": "after", "snippet_id": SNIP, "use_saved": True,
        })
        assert loaded.get_json() == {"session_id": TAKE, "line": "We start.", "audio": "AQID", "saved": True}
        generate.assert_not_called()


def test_a_voice_direction_uses_the_acted_recordings_authorized_elevenlabs_playback(client):
    from types import SimpleNamespace
    from services.authorized_provider import ProviderCoordinates

    headers = {"Authorization": "Bearer test"}
    database = Mock()
    database.v2_get_session_by_id.return_value = {**ACTED, "recording_id": "registered-source"}
    database.get_snippets_by_session.return_value = []
    database.get_snippet_by_id.return_value = {**MOMENT, "session_id": TAKE}
    path = f"/v2/user/speaking-patterns/acted/{TAKE}/moment"

    with (patch("routes.v2.speaking_patterns.db", database),
          patch("routes.v2.speaking_patterns._pairs", return_value=[]),
          patch("services.acted_after.Config.SUPABASE_JWT_SECRET", "test-secret"),
          patch("services.acted_after.revision", return_value=0),
          patch("services.ai_voice_clone.available_to", return_value=True),
          patch("services.llm.chat_complete", return_value=SimpleNamespace(text='{"pace_ratio":0.8,"pitch_shift_st":-2}')),
          patch("services.vv_suite._clip_pcm"),
          patch("services.intervention_vv.for_clip", return_value={
              "line": "We start.", "audio": "AQID", "guided": "direction",
          }) as guide,
          patch("services.authorized_voice_provider.AuthorizedVoiceProvider") as provider,
          patch("services.audio_metrics.decode_audio_to_pcm", return_value=[0.1, 0.2]),
          patch("services.intervention_vv._wav", return_value="BAUG")):
        provider.return_value.convert.return_value.audio = b"rendered-by-elevenlabs"
        got = client.post(path, headers=headers, json={
            "action": "after", "snippet_id": SNIP, "direction": "More serious and slower",
        })
        assert got.status_code == 200
        assert got.get_json()["audio"] == "BAUG"
        assert got.get_json()["receipt"]
        assert guide.call_args.kwargs["delivery"] == {"pace_ratio": 0.8, "pitch_shift_st": -2}
        assert provider.call_args.args[1] == ProviderCoordinates("", TAKE, "registered-source")
        provider.return_value.convert.assert_called_once()
        assert provider.return_value.convert.call_args.kwargs["audio"] == b"\x01\x02\x03"
        provider.return_value.create_voice.assert_not_called()

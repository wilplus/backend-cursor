"""STORY: The founder compares a demonstration with the exact selected passage.
OUTCOME: The conversation uses aligned evidence and a saved blind observation.
"""
from uuid import uuid4

import pytest

from services import founder_clip_chat as chat
from services.refusal import Refusal


def test_katie_context_uses_only_the_aligned_passage_and_marks_a_missing_demo():
    case = chat.case_for(None, str(uuid4()), {})
    context, demo = chat._question_data(case, [], chat._original(None, case), "How long was the pause after plus?")
    assert case.clip["start_ms"] == case.words[0]["start_ms"] == 220490
    assert case.clip["end_ms"] == case.words[-1]["end_ms"] == 223970
    assert context["original"]["pause_after_plus"] == {"after": "plus,", "before": "who", "ms": 580}
    assert context["original"]["vv"]["version"] == "vv-1"
    assert context["listening_impression_scope"] == "whole excerpt"
    assert context["coach_demo"] is None and demo is None


def test_demo_gap_requires_unique_word_alignment_and_saved_demo_id():
    case = chat.case_for(None, str(uuid4()), {})
    item = {"kind": "demonstration", "id": str(uuid4()), "detail": {
        "transcript": "In this case, plus. Who can see?", "vv": {"version": "vv-1"}, "words": [],
    }}
    context, demo = chat._question_data(case, [item], chat._original(None, case), "Compare our pauses.")
    assert demo == item["id"]
    assert "unavailable" in context["coach_demo"]["pause_after_plus"]


def test_a_take_without_the_curators_saved_blind_review_cannot_open_chat(monkeypatch):
    take_id = str(uuid4())
    monkeypatch.setattr(chat.real_take_reviews, "_take", lambda _database, found: {"id": found})
    monkeypatch.setattr(chat.real_take_reviews, "_events", lambda _database, _curator, _takes: [])
    with pytest.raises(Refusal, match="NOT_FOUND") as rejected:
        chat.case_for(None, str(uuid4()), {"take_id": take_id, "review_id": str(uuid4())})
    assert rejected.value.status == 404


def test_saved_pause_shows_the_original_and_demo_in_the_right_order(monkeypatch):
    case = chat.case_for(None, str(uuid4()), {})
    demo = {"kind": "demonstration", "id": str(uuid4()), "detail": {"words": [
        {"text": "plus,", "start_ms": 100, "end_ms": 220},
        {"text": "Who", "start_ms": 620, "end_ms": 800},
    ]}}
    question = "How does my pause after ‘plus’ compare with Katie’s?"
    old_answer = {"kind": "exchange", "id": str(uuid4()), "detail": {
        "question": question, "reply": "The original was 400 ms and the demo was 580 ms.",
        "demo_id": demo["id"],
    }}
    displayed = chat._exchange(None, case, [demo], old_answer)
    assert displayed["comparison"]["original"]["ms"] == 580
    assert displayed["comparison"]["coach_demo"]["ms"] == 400
    assert displayed["comparison"]["delta_ms"] == -180
    assert displayed["historical_comparison"] is True
    assert old_answer["detail"]["reply"] == displayed["reply"]
    assert chat._pause_token("Could you draft feedforward for the pause after plus?") is None

    inserted = {}
    monkeypatch.setattr(chat, "_insert", lambda _db, _case, event_id, kind, detail: inserted.update(
        id=event_id, kind=kind, detail=detail))
    chat._save_pause(None, case, str(uuid4()), question, "plus", demo)
    event = inserted.copy()
    monkeypatch.setattr(chat, "_event", lambda _db, _case, event_id, kind: (
        event if (event_id, kind) == (event["id"], "exchange") else None))
    chat._save_activity(None, case, "evaluation", {
        "comparison_id": event["id"], "expected": "longer", "delta_ms": 180,
    })
    detail = inserted["detail"]
    assert detail["comparison"]["demo_id"] == demo["id"]
    assert detail["comparison"]["delta_ms"] == -180
    assert detail["expected"] == "longer"
    assert detail["observed"] == "shorter"
    assert detail["passed"] is False


def test_synthetic_take_runs_from_blind_review_to_pilot_jsonl(monkeypatch, tmp_path):
    import base64
    import io
    import json
    import wave
    from types import SimpleNamespace

    import numpy as np
    from flask import Flask

    import auth
    from config import Config
    from routes import admin
    from routes.v2 import founder_clip_chat, real_take_reviews, register_domains
    from routes.v2.blueprint import v2_bp
    from services import coach_feedforward, feedforward_experiment, founder_clip_chat as chat_service
    from services.processing_authorization import ProcessingAuthorizationService
    from services.refusal import Refusal
    from tests.fakes import FakeResult, FakeSupabaseClient

    take_id, recording, principal, speaker, reviewer, user, project, grant, audio_id = (str(uuid4()) for _ in range(9))
    frontend = "112233445566"
    backend = "aba" * 13 + "a"
    text = [
        "We ship today because customers need it.", "That contrast makes the choice clear.", "The checklist has three lines.",
        "Maybe that wording belongs here.", "The reason needs context.", "This slide lists two dates.",
    ]
    snippets = []
    for index, phrase in enumerate(text, 1):
        start = index * 3
        snippets.append({"id": str(uuid4()), "session_id": take_id, "user_id": user, "recording_id": recording,
                         "start_offset_ms": start * 1000, "duration_ms": 2400,
                         "words": [{"word": word, "start": start + offset * .32, "end": start + offset * .32 + .16}
                                   for offset, word in enumerate(phrase.split())]})
    take = {"id": take_id, "arc_id": project, "user_id": user, "recording_id": recording, "source": "audit_upload",
            "analysis_state": "ready", "created_at": "2026-12-02T10:00:00Z", "take_index": 1}
    review_events, claims = [], []
    split = [{"split": "test"}]
    consent = {"active": True, "grant_event_id": grant, "granted_at": "2026-12-01T10:00:00Z",
               "consent_policy_version": "synthetic-v1"}

    def save_review(query):
        names = {"review_id": "review", "take_id": "take", "recording_id": "recording", "grant_id": "grant",
                 "better_take_id": "better_take", "better_recording_id": "better_recording", "start_ms": "start",
                 "end_ms": "end", "version": "version", "observation": "observation", "nomination": "nomination",
                 "approved": "approved"}
        row = {name: query.payload["p_" + param] for name, param in names.items()}
        if row["version"] == 0:
            assert row["observation"]["description"].strip()
        row["decision"] = ((row["approved"] or {}).get("intervention") or {}).get("decision")
        review_events.append(row)
        return FakeResult(row)

    class FixtureStore(FakeSupabaseClient):
        def table(self, name):
            self.tables.pop(name, None)
            return super().table(name)

    store = FixtureStore({
        "v2_sessions": lambda query: [] if any(method == "gt" for method, *_ in query.calls) else [take],
        "owner_principals": [{"id": principal, "user_id": user}],
        "processing_recording_attempts": [{"id": recording, "acquisition_principal_id": principal}],
        "processing_audio_objects": [{"id": audio_id}],
        "retention_cleaner_audio_claims": claims,
        "real_take_reviews": lambda _: sorted(review_events, key=lambda row: row["version"]),
        "ml_speaker_principals": [{"speaker_id": speaker}],
        "ml_speaker_split_assignments": split,
    }, rpc_rows={
        "get_phase1_processing_authorization_v1": [{"authorized": True, "pooled_learning_eligible": False}],
        "save_real_take_review": save_review,
    })
    playback_url = "https://synthetic.invalid/take.wav"
    database = SimpleNamespace(
        client=store, get_project_owner_principal=lambda _: principal,
        get_mlc2_training_consent_status=lambda _: consent.copy(),
        get_recording=lambda *_args, **_kwargs: {
            "session_v2_id": take_id, "user_id": user, "recording_origin": "willab_lab",
            "audio_url": playback_url, "duration": 21,
        },
        get_snippets_by_session=lambda *_args, **_kwargs: snippets,
    )
    for module in (real_take_reviews, founder_clip_chat):
        monkeypatch.setattr(module, "db", database)
    monkeypatch.setattr(Config, "CODE_COMMIT_SHA", backend)
    monkeypatch.setattr(Config, "ADMIN_EMAIL", "coach@example.invalid")
    monkeypatch.setattr(Config, "MISTRAL_API_KEY", None)
    monkeypatch.setattr(Config, "SUPABASE_JWT_SECRET", "synthetic-example-secret")
    monkeypatch.setattr(admin, "is_admin", lambda _: True)
    monkeypatch.setattr(auth, "verify_supabase_token", lambda token: {
        "sub": reviewer, "email": f"{token}@example.invalid",
    })
    register_domains()
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(v2_bp, url_prefix="/v2")
    client = app.test_client()
    headers = {"Authorization": "Bearer coach"}
    root = "/v2/user/speaking-patterns"
    desk = f"{root}/real-takes"
    detail = f"{desk}/{take_id}"
    export_url = f"{root}/founder-chat/training"
    request = {"take_id": take_id, "scope": "take", "frontend_build": frontend}

    def post(path, json_body, status=200):
        response = client.post(path, headers=headers, json=json_body)
        assert response.status_code == status, response.get_json()
        return response.get_json()

    def judge(window, kind, description=""):
        return post(detail, {"action": "observe", "guided": True, "blind": True, "kind": kind, "description": description,
                             "command_id": str(uuid4()), "frontend_build": frontend, **window})["review_id"]

    def approve(review, **fields):
        return post(detail, {"action": "approve", "guided": True, "review_id": review, "version": 1,
                             "command_id": str(uuid4()), **fields})

    initial = client.get(detail + "?guided=1", headers=headers).get_json()
    assert initial["playback"]["url"] == playback_url and initial["blind_pass_complete"] is False
    first, strength, quiet, unsure, rejected, overlap = initial["review_moments"]
    feedback_id = judge(first, "error")
    blinded = client.get(detail, headers=headers).get_json()
    [saved] = blinded["reviews"]
    assert saved["nomination"] is saved["proposal"] is saved["coaching"] is None
    assert saved["observation"]["description"] == ""
    blocked = post(detail, {"action": "preview_example", "review_id": feedback_id}, 409)
    assert blocked["code"] == "BLIND_PASS_INCOMPLETE"
    assert post(detail, {"action": "preview_coach_voice", "review_id": feedback_id}, 409)["code"] == "BLIND_PASS_INCOMPLETE"
    assert post(detail, {"action": "prepare_feedforward", "review_id": feedback_id, "blind": True}, 409)["code"] == "BLIND_PASS_INCOMPLETE"
    assert post(export_url, {**request, "action": "preview"}, 409)["code"] == "BLIND_PASS_INCOMPLETE"

    praise_note = "A firm, steady voice on 'choice clear' makes the contrast land."
    praise_draft = "Your voice stayed firm on ‘choice clear’. Keep that same steadiness when you land a contrast."
    draft_context = {"fragment": text[1], "language": "en", "intent": "praise", "measured_cue": None,
                     "measured_direction": None, "coach_observation": praise_note}
    provider_steps = []

    def permit(service, **values):
        assert service.enforced
        assert (values["acquisition_principal_id"], values["take_id"], values["recording_id"]) == (
            principal, take_id, recording,
        )
        assert (values["provider"], values["operation_kind"]) == ("mistral", "feedback_generation")
        provider_steps.append("permit")
        return {"permit_id": "coaching-draft-permit"}

    def complete(**values):
        provider_steps.append("draft")
        assert json.loads(values["messages"][1]["content"]) == draft_context
        assert values["response_format"]["type"] == "json_schema"
        content = json.dumps({"coaching_text": praise_draft, "rewrite": ""})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    with monkeypatch.context() as writer:
        writer.setattr(Config, "MISTRAL_API_KEY", "synthetic-provider-key")
        writer.setattr(Config, "MISTRAL_MODEL", "synthetic-mistral")
        writer.setattr(ProcessingAuthorizationService, "issue_provider_permit", permit)
        writer.setattr(ProcessingAuthorizationService, "record_provider_event", lambda *_args, **_kwargs: None)
        writer.setattr("services.llm_usage.record_chat_usage", lambda **_kwargs: None)
        writer.setattr("services.chat_provider.build_chat_client",
                       lambda _: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete))))
        praise_id = judge(strength, "praise", praise_note)
    assert provider_steps == ["permit", "draft"]
    quiet_id = judge(quiet, "control")
    unsure_id = judge(unsure, "unsure")
    reject_id = judge(rejected, "praise")
    unsure_fragment_id = judge({"start_ms": overlap["start_ms"], "end_ms": overlap["start_ms"] + 375}, "unsure")
    overlap_id = judge(overlap, "control")
    revealed = client.get(detail + "?guided=1", headers=headers).get_json()
    assert revealed["blind_pass_complete"]
    packages = {item["id"]: item["coaching"] for item in revealed["reviews"] if item.get("coaching")}
    assert set(packages) == {feedback_id, praise_id, reject_id}
    assert packages[feedback_id]["coaching_text"] == ""
    assert packages[feedback_id]["rewrite"] == ""
    assert packages[praise_id]["coaching_text"] == praise_draft
    assert packages[praise_id]["rewrite"] == ""
    assert packages[reject_id]["coaching_text"] == ""
    exact_request = {"action": "preview", "take_id": take_id, "review_id": feedback_id}
    assert post(export_url, exact_request, 409)["code"] == "APPROVAL_REQUIRED"

    exercise = {"tool": "pause", "direction": "add", "line": text[0], "pause_after": 3,
                "instruction": "Pause after today before giving the reason.", "goal": "Let the deadline land separately."}
    with io.BytesIO() as raw:
        with wave.open(raw, "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\x00" * 800)
        audio = base64.b64encode(raw.getvalue()).decode()
    example = post(detail, {"action": "preview_example", "review_id": feedback_id,
                            "example": {"content_type": "audio/wav", "audio": audio}, "exercise": exercise})
    approve(feedback_id, coaching_text="Give the deadline a moment to land.", coaching_text_stamp="changed",
            stamps={"spot": "yes", "exercise": "changed", "note": "changed"},
            intervention={"decision": "approve", "exercise": exercise, "example": example})
    approve(praise_id, coaching_text="Keep making that contrast clear.", coaching_text_stamp="changed",
            stamps={"spot": "yes", "exercise": "skip", "note": "skip"},
            intervention={"decision": "approve", "exercise": packages[praise_id]["exercise"]})
    practice = {"tool": "rehearse", "direction": "say_it", "line": text[1], "pause_after": None,
                "instruction": "Keep the same pace and energy.", "goal": "Repeat the clear contrast."}
    approve(praise_id, version=2, coaching_text="Keep making that contrast clear.", coaching_text_stamp="changed",
            stamps={"spot": "yes", "exercise": "changed", "note": "changed"},
            intervention={"decision": "approve", "exercise": practice})
    approval = approve(reject_id, intervention={"decision": "reject", "reason": "The suggested exercise misses the point.",
                                                 "exercise": packages[reject_id]["exercise"]})
    assert approval["version"] == 1
    library = client.get(desk + "?room=library", headers=headers).get_json()
    assert {item["review_id"] for item in library["items"]} == {feedback_id, praise_id}
    restored = post(detail, {"action": "read_example", "review_id": feedback_id, "version": 1})
    assert restored["audio"] == audio

    speaker_audio = base64.b64encode(b"ID3 synthetic feedforward").decode()
    monkeypatch.setattr(coach_feedforward, "_speaker_voice", lambda *_: "synthetic-speaker-voice")

    def render(db, curator, scoped_take, source_object, words, demo, direction):
        assert (db, curator, scoped_take["user_id"], source_object) == (database, reviewer, user, audio_id)
        assert " ".join(word["text"] for word in words) == text[0]
        assert demo == restored and direction == "Make the deadline more energetic."
        return {"source": coach_feedforward.SOURCE, "audio": speaker_audio, "content_type": "audio/mpeg",
                "source_audio_object_id": audio_id, "duration_ms": 2000, "model": "synthetic-sts",
                "speaker_voice_fingerprint": coach_feedforward._voice_fingerprint("synthetic-speaker-voice"),
                "coach_demo": demo, "delivery_direction": direction}

    monkeypatch.setattr(coach_feedforward, "render", render)
    coached = post(detail, {"action": "preview_coach_voice", "review_id": feedback_id,
                            "exercise": exercise, "version": 1, "delivery_direction": "Make the deadline more energetic."})
    approved_example = {"decision": "approve", "exercise": exercise, "example": coached}
    approve(feedback_id, version=2, coaching_text="Give the deadline a moment to land.", coaching_text_stamp="changed",
            stamps={"spot": "yes", "exercise": "changed", "note": "changed"}, intervention=approved_example)
    reopened = post(detail, {"action": "read_example", "review_id": feedback_id, "version": 2})
    assert reopened["audio"] == speaker_audio
    assert reopened["coach_demo"]["audio"] == audio

    # Exercise the real workbench API while stubbing only authorization/provider boundaries.
    # Provider labels and errors stay sealed until the complete listening pass returns them.
    with monkeypatch.context() as experiment:
        direction = "Read the whole passage slightly slower than the original."
        calls = []
        experiment.setattr(chat_service, "_founder_adapter", lambda *_: object())
        experiment.setattr(coach_feedforward, "direction_controls", lambda _, value: {"pace_ratio": .85} if value == direction else {})
        experiment.setattr(coach_feedforward, "read_demo", lambda *_: (None, np.zeros(27_200), {}, "en"))
        experiment.setattr(coach_feedforward, "_check_output", lambda *_: 2100)

        def voxtral(_database, _take, _snippet, payload, words, *_range, delivery):
            assert payload["exercise"]["line"] == " ".join(word["text"] for word in words) == text[0]
            calls.append(("voxtral", dict(delivery)))
            return {"audio": speaker_audio, "content_type": "audio/mpeg", "source": "voxtral_fragment", "source_claim_id": take_id}

        def eleven_written(_database, _take, _words, controls, _length, *, retry_words):
            assert not retry_words
            calls.append(("elevenlabs", "written", controls))
            raise Refusal("COACH_VOICE_CHECK_FAILED", "Wrong words in the test render.", 422)

        def eleven_recording(_database, _curator, _take, _source, _words, demo, supplied, *, controls, original_seconds):
            assert demo["audio"] == audio and original_seconds > 2
            calls.append(("elevenlabs", "both" if supplied else "recording", controls))
            return {"audio": speaker_audio, "content_type": "audio/mpeg"}

        experiment.setattr("services.real_take_reviews._shared_voxtral_preview", voxtral)
        experiment.setattr(coach_feedforward, "render_written", eleven_written)
        experiment.setattr(coach_feedforward, "render", eleven_recording)
        input_data = {"review_id": feedback_id, "demo": restored, "direction": direction}
        number_of_events = len(review_events)
        started = post(detail, {**input_data, "action": "prepare_feedforward", "blind": True})
        assert set(started) == {"run", "count", "direction"} and started["count"] == 6
        reveal = {"action": "reveal_feedforward", "review_id": feedback_id, "run": started["run"]}
        assert post(detail, {**reveal, "judgments": []}, 409)["code"] == "FEEDFORWARD_REVIEW_INCOMPLETE"
        render_clip = {**input_data, "action": "render_feedforward", "run": started["run"]}
        clips = [post(detail, {**render_clip, "index": index}) for index in range(6)]
        assert all(set(clip) <= {"attempt", "media"} for clip in clips)
        assert all(set(clip["media"]) == {"audio", "content_type"} for clip in clips if "media" in clip)
        assert sum("media" not in clip for clip in clips) == 1
        judgments = [{"attempt": clip["attempt"], "status": "rated", "scores": [4, 3, 5]} if "media" in clip
                     else {"attempt": clip["attempt"], "status": "failed"} for clip in clips]
        changed_order = [judgments[1], judgments[0], *judgments[2:]]
        post(detail, {**reveal, "judgments": changed_order}, 400)
        results = post(detail, {**reveal, "judgments": judgments})["results"]
        assert {(trial["provider"], trial["guidance"]) for trial in results} == {
            (provider, mode) for provider in ("voxtral", "elevenlabs") for mode in ("written", "recording", "both")}
        assert next(trial for trial in results if trial["status"] == "failed")["error"] == "COACH_VOICE_CHECK_FAILED"
        assert sum(provider == "voxtral" for provider, *_ in calls) == 3
        voxtral_rates = sorted(round(controls["pace_ratio"], 2) for provider, controls, *_ in calls if provider == "voxtral")
        assert voxtral_rates == [.85, .85, 1.22]
        assert ("elevenlabs", "both", {"pace_ratio": .85}) in calls
        assert ("elevenlabs", "recording", {}) in calls
        experiment.setattr(feedforward_experiment, "_default_direction", lambda *_: direction)
        automatic = post(detail, {"action": "prepare_feedforward", "review_id": feedback_id,
                                  "providers": ["voxtral"], "guidance": "written", "automatic": True})
        assert automatic["count"] == 1 and automatic["direction"] == direction
        quick = post(detail, {"action": "render_feedforward", "review_id": feedback_id, "run": automatic["run"], "index": 0})
        assert quick["media"]["source"] == "voxtral_fragment" and quick["media"]["receipt"]

        def incorrect_script(*_):
            raise Refusal("COACH_WORDS_CHANGED", "The recorded script differs.", 422)

        def written_preview(*_, retry_words):
            calls.append(("elevenlabs", "retry_words", retry_words))
            return {"audio": speaker_audio, "content_type": "audio/mpeg"}

        experiment.setattr(coach_feedforward, "read_demo", incorrect_script)
        experiment.setattr(coach_feedforward, "render_written", written_preview)
        lookup = {"review_id": feedback_id}
        automatic = post(detail, {**lookup, "action": "prepare_feedforward", "providers": ["elevenlabs"],
                                  "guidance": "written", "automatic": True})
        assert automatic["direction"] == direction
        assert post(detail, {**lookup, "action": "render_feedforward", "run": automatic["run"], "index": 0})["media"]["audio"] == speaker_audio
        assert calls[-1] == ("elevenlabs", "retry_words", True)
        bad_demo = post(detail, {**input_data, "action": "prepare_feedforward", "blind": True})
        attempts = [
            post(detail, {**input_data, "action": "render_feedforward", "run": bad_demo["run"], "index": index})
            for index in range(6)
        ]
        assert sum("media" in clip for clip in attempts) == 2
        assert all("error" not in clip for clip in attempts)
        checked = post(detail, {**reveal, "run": bad_demo["run"], "judgments": [
            {"attempt": clip["attempt"], "status": "skipped" if "media" in clip else "failed"} for clip in attempts
        ]})["results"]
        assert all(trial["status"] == ("skipped" if trial["guidance"] == "written" else "failed") for trial in checked)
        assert all(trial["error"] == (None if trial["guidance"] == "written" else "COACH_WORDS_CHANGED") for trial in checked)
        assert len(review_events) == number_of_events
        claims.append({"audio_object_id": audio_id})
        post(detail, {**reveal, "judgments": judgments}, 404)
        claims.clear()

    preview = post(export_url, {**request, "action": "preview"})
    download_request = {**request, "action": "export", "format": "pilot-jsonl-v1", "fingerprint": preview["fingerprint"]}
    response = post(export_url, download_request)
    manifest, *rows = [json.loads(line) for line in response["jsonl"].splitlines()]
    assert rows == preview["rows"]
    assert response["filename"] == "take-training-pilot-partial.jsonl"
    assert manifest["purpose"] == "coach_pilot" and manifest["coverage"] == "partial"
    assert manifest["scope"] == "take" and manifest["type"] == "manifest" and manifest["row_count"] == 9
    assert {**preview["manifest"], "exported_at": manifest["exported_at"]} == manifest
    assert manifest["training_consent"] == {"grant_event_id": grant, "granted_at": consent["granted_at"],
                                            "policy_version": "synthetic-v1"}
    assert manifest["export_builds"] == {"backend": backend, "frontend": frontend}
    assert {row["speaker_code"] for row in rows} == {manifest["speaker_code"]}
    assert {row["split"] for row in rows} == {"test"}
    assert all(value not in response["jsonl"] for value in (audio, speaker_audio, playback_url))
    assert reviewer not in response["jsonl"] and principal not in response["jsonl"]

    by_review = {item["review_id"]: item for item in manifest["judgments"]}
    assert by_review[unsure_id]["exclusion"] == by_review[unsure_fragment_id]["exclusion"] == "unsure"
    assert by_review[unsure_fragment_id]["window"] == "additional_fragment"
    assert by_review[overlap_id]["exclusion"] == "overlapping_judgment"
    assert by_review[reject_id]["approval_decision"] == "reject"
    assert by_review[reject_id]["exclusion"] == "rejected"
    assert by_review[praise_id]["judgment"] == "praise"
    assert by_review[praise_id]["stamps"]["exercise"] == "changed"
    assert by_review[feedback_id]["rubric_version"] == "founder-take-two-pass-v1"
    by_case = {(row["source"]["review_id"], row.get("task", row["component"])): row for row in rows}
    moment = by_case[feedback_id, "moment_picker"]
    assert moment["input"] == {"fragment": text[0], "language": "en"}
    assert moment["target"] == {"decision": "coach", "observation": ""}
    assert moment["provenance"]["picker_evidence"]["source"] == "review_time_picker"
    intervention = by_case[feedback_id, "intervention_picker"]
    assert intervention["input"] == {**moment["input"], "moment_decision": "coach"}
    assert intervention["target"] == {"tool": "pause", "direction": "add", "pause_after": 3}
    writer = by_case[feedback_id, "retry_instruction"]
    assert writer["input"] == {**moment["input"], "practice_line": text[0], "exercise": "pause", "direction": "add",
                                "pause_after": "today", "pause_before": "because",
                                "default_instruction": "Leave one beat at the marked boundary."}
    assert writer["target"] == {"instruction": exercise["instruction"]}
    assert writer["provenance"]["original_draft"]["provider"] == "rules"
    strength_exercise = by_case[praise_id, "intervention_picker"]
    assert strength_exercise["input"] == {"fragment": text[1], "language": "en", "moment_decision": "praise"}
    assert strength_exercise["target"] == {"tool": "rehearse", "direction": "say_it", "pause_after": None}
    strength_note = by_case[praise_id, "retry_instruction"]
    assert strength_note["target"] == {"instruction": practice["instruction"]}
    coaching = by_case[praise_id, "coaching_text"]
    assert coaching["input"] == draft_context
    assert coaching["target"] == {"coaching_text": "Keep making that contrast clear.", "rewrite": ""}
    assert coaching["provenance"]["original_draft"] == {
        "provider": "mistral", "model": "synthetic-mistral", "prompt_version": "real-take-coaching-package-v2",
        "coaching_text": praise_draft, "rewrite": "",
    }
    assert by_case[feedback_id, "coaching_text"]["input"]["coach_observation"] == moment["target"]["observation"]
    assert by_case[feedback_id, "coaching_text"]["provenance"]["original_draft"]["provider"] == "rules"
    assert by_case[quiet_id, "moment_picker"]["target"]["decision"] == "leave_alone"
    assert by_case[quiet_id, "moment_picker"]["source"]["approval_version"] is None
    assert preview["whole_take_negative_count"] == 1
    (tmp_path / response["filename"]).write_text(response["jsonl"], encoding="utf-8")

    exact_review = post(export_url, exact_request)
    assert exact_review["manifest"]["scope"] == "review"
    assert {row["source"]["review_id"] for row in exact_review["rows"]} == {feedback_id}
    original = next(row for row in review_events if row["review_id"] == feedback_id and row["version"] == 0)
    # Load the earlier saved rule-draft format from before contextual drafting.
    original["nomination"]["coaching"]["coaching_draft"] = {"provider": "rules"}
    archived = post(export_url, exact_request)
    [archived_draft] = [row for row in archived["rows"] if row.get("task") == "coaching_text"]
    assert "coach_observation" not in archived_draft["input"]
    assert archived_draft["provenance"]["prompt_version"] == "real-take-coaching-package-v1"
    assert post(export_url, {**download_request, "format": None}, 409)["code"] == "EXPORT_FORMAT_REQUIRED"
    assert client.post(export_url, headers={"Authorization": "Bearer someone-else"}, json=download_request).status_code == 403
    split.clear()
    unassigned = post(export_url, {**request, "action": "preview"})
    assert post(export_url, {**download_request, "fingerprint": unassigned["fingerprint"]}, 409)["code"] == "EXPORT_UNAVAILABLE"
    split.append({"split": "test"})
    claims.append({"audio_object_id": audio_id})
    assert post(export_url, download_request, 404)["code"] == "NOT_FOUND"
    claims.clear()
    consent["active"] = False
    assert post(export_url, download_request, 404)["code"] == "NOT_FOUND"
    consent["active"] = True

    # A revision that only changes an audit decision must still invalidate the preview.
    post(detail, {"action": "approve", "guided": True, "review_id": reject_id, "version": 2, "command_id": str(uuid4()),
                  "intervention": {"decision": "reject", "reason": "Still no suitable intervention.",
                                   "exercise": packages[reject_id]["exercise"]}})
    assert post(export_url, download_request, 409)["code"] == "PREVIEW_CHANGED"

    # Skipping the audio on a newer version must neither reattach the saved
    # example nor mistake choosing the original words for a skipped rephrase.
    approve(feedback_id, version=3, coaching_text="Give the deadline a moment to land.", coaching_text_stamp="changed",
            rewrite="", rewrite_stamp="keep_original", feedforward_skipped=True,
            stamps={"spot": "yes", "exercise": "skip", "note": "skip"},
            intervention={"decision": "approve", "exercise": exercise})
    reopened_take = client.get(detail + "?guided=1", headers=headers).get_json()
    saved_feedback = next(item for item in reopened_take["reviews"] if item["id"] == feedback_id)
    saved_approval = saved_feedback["versions"][-1]["approved"]
    assert saved_approval["rewrite_stamp"] == "keep_original" and saved_approval["feedforward_skipped"] is True
    assert saved_approval["intervention"]["has_example"] is False
    post(detail, {"action": "read_example", "review_id": feedback_id, "version": 3}, 404)
    skipped = post(export_url, exact_request)
    skipped_download = post(export_url, {**exact_request, "action": "export", "format": "pilot-jsonl-v1",
                                         "fingerprint": skipped["fingerprint"]})
    skipped_manifest, *skipped_rows = [json.loads(line) for line in skipped_download["jsonl"].splitlines()]
    [skipped_judgment] = skipped_manifest["judgments"]
    assert skipped_judgment["rewrite_stamp"] == "keep_original" and skipped_judgment["feedforward_skipped"] is True
    [kept_words] = [row for row in skipped_rows if row.get("task") == "coaching_text"]
    assert kept_words["provenance"]["rewrite_stamp"] == "keep_original"

    snippets[2]["words"][0]["word"] = "A"
    changed_words = post(export_url, {**request, "action": "preview"})
    assert changed_words["whole_take_negative_count"] == 0
    assert next(item for item in changed_words["manifest"]["judgments"]
                if item["review_id"] == quiet_id)["exclusion"] == "alignment_changed"
    review_events[0]["nomination"].pop("guided")
    assert post(export_url, {**request, "action": "preview"}, 409)["code"] == "GUIDED_PASS_REQUIRED"


def test_take_exports_share_one_code_across_the_speakers_principals():
    from types import SimpleNamespace
    from services.speaker_split import SPLIT_POLICY_VERSION, speaker_export_identity
    from tests.fakes import FakeSupabaseClient

    speaker, other = (str(uuid4()) for _ in range(2))
    principals = {"first-account": speaker, "second-account": speaker, "other-account": other}

    def bindings(query):
        principal = next(args[1] for method, args, _ in reversed(query.calls) if method == "eq")
        return [{"speaker_id": principals[principal]}] if principal in principals else []

    def assignments(query):
        assert ("eq", ("split_policy_version", SPLIT_POLICY_VERSION), {}) in query.calls
        return [{"split": "test"}]

    database = SimpleNamespace(client=FakeSupabaseClient({
        "ml_speaker_principals": bindings, "ml_speaker_split_assignments": assignments,
    }))
    first = speaker_export_identity(database, "first-account")
    assert first[0] == "test" and first[1].startswith("spk_")
    assert first == speaker_export_identity(database, "second-account")
    assert first != speaker_export_identity(database, "other-account")
    assert speaker not in first[1]
    assert speaker_export_identity(database, "unbound") == (None, None)


def test_katie_audit_chat_is_excluded_from_training_preview():
    from services import real_take_training as training

    with pytest.raises(Refusal, match="REAL_TAKE_REQUIRED"):
        training.preview_or_export(None, str(uuid4()), {"action": "preview"})

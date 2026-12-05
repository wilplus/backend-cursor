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


def test_training_preview_exports_the_blind_choice_and_approved_targets_separately(monkeypatch, caplog):
    from dataclasses import replace
    from services import real_take_training as training

    take = {"id": str(uuid4()), "user_id": str(uuid4()), "principal": str(uuid4())}
    review_id, recording = str(uuid4()), str(uuid4())
    fragment = "We should ship the fix today. Customers need the answer now."
    case = chat.Case(str(uuid4()), review_id, {}, [{"text": word} for word in fragment.split()],
                     take=take, take_approval_version=2)
    speaker_code = "spk_123456789012345678901234"
    original = {
        "take_id": take["id"], "review_id": review_id, "recording_id": recording, "start_ms": 4100, "end_ms": 8600,
        "observation": {"kind": "error", "description": "The deadline runs into the reason.", "words": fragment},
        "nomination": {"id": str(uuid4()), "start_ms": 4100, "end_ms": 8600, "relation": "exact",
                       "review_mode": "blind", "word_tokens": fragment.split(),
                       "picker_evidence": {"rules": "vv-picker-1", "library": {"revision": "fixed"}},
                       "proposal": {"version": "exact-take-intervention-1", "exercise": {
                           "tool": "sniper", "direction": "slower", "line": fragment,
                           "instruction": "Say the whole sentence more slowly.", "pause_after": None}}},
    }
    stamps = {"spot": "changed", "exercise": "changed", "note": "changed"}
    approved = {"version": 2, "approved": {"stamps": stamps, "intervention": {"decision": "approve", "exercise": {
        "tool": "pause", "direction": "add", "line": fragment, "goal": "The deadline and reason land separately.",
        "pause_after": 6, "instruction": "Pause after ‘today’ before you explain why.",
    }, "example": {"audio": "unused-audio"}}}}
    monkeypatch.setattr(training, "case_with_review", lambda *_args: (case, original, approved))
    monkeypatch.setattr(training, "speaker_export_identity", lambda *_args: ("test", speaker_code))

    exercise = approved["approved"]["intervention"]["exercise"]
    corrected_instruction = exercise["instruction"]
    exercise["instruction"] = original["nomination"]["proposal"]["exercise"]["instruction"]
    stale = training.preview_or_export(None, case.curator, {"action": "preview"})
    assert [row["component"] for row in stale["rows"]] == ["moment_picker", "intervention_picker"]
    assert stale["missing"] == ["mistral_coaching_writer"]
    assert training.preview_or_export(None, case.curator, {
        "action": "export", "fingerprint": stale["fingerprint"],
    }) == stale

    exercise["instruction"] = corrected_instruction
    view = training.preview_or_export(None, case.curator, {"action": "preview"})
    moment, intervention, writer = view["rows"]
    assert view["split"] == "test" and view["speaker_code"] == speaker_code
    assert {row["speaker_code"] for row in view["rows"]} == {speaker_code}
    assert view["approval_version"] == 2 and view["missing"] == []
    assert moment["target"] == {"decision": "coach", "observation": "The deadline runs into the reason."}
    assert intervention["target"] == {"tool": "pause", "direction": "add", "pause_after": 6}
    assert intervention["provenance"]["original_proposal"]["tool"] == "sniper"
    assert writer["target"]["instruction"] == "Pause after ‘today’ before you explain why."
    assert moment["provenance"]["label"] == "blind_coach"
    assert moment["provenance"]["picker_evidence"]["library"]["revision"] == "fixed"
    assert writer["input"] == {
        "fragment": fragment, "language": "en", "practice_line": fragment,
        "exercise": "pause", "direction": "add", "pause_after": "today.", "pause_before": "Customers",
        "default_instruction": "Leave one beat at the marked boundary.",
    }
    assert writer["provenance"]["original_draft"]["exercise"]["tool"] == "sniper"
    assert "unused-audio" not in repr(view)

    request = {"action": "export", "fingerprint": view["fingerprint"]}
    with caplog.at_level("INFO", logger=training.logger.name):
        assert training.preview_or_export(None, case.curator, request) == view
    assert "split=test rows=3" in caplog.text

    for field, component in zip(stamps, training._COMPONENTS):
        stamps[field] = "skip"
        partial = training.preview_or_export(None, case.curator, {"action": "preview"})
        assert partial["missing"] == [component]
        assert [row["component"] for row in partial["rows"]] == [name for name in training._COMPONENTS if name != component]
        stamps[field] = "changed"
    approved["approved"].pop("stamps")
    assert training.preview_or_export(None, case.curator, {"action": "preview"})["rows"] == []
    approved["approved"]["stamps"] = stamps

    approved["approved"]["intervention"]["exercise"]["instruction"] = "Hold one beat after ‘today’."
    with pytest.raises(Refusal, match="PREVIEW_CHANGED"):
        training.preview_or_export(None, case.curator, request)

    monkeypatch.setattr(training, "speaker_export_identity", lambda *_args: (None, None))
    pending = training.preview_or_export(None, case.curator, {"action": "preview"})
    assert pending["split"] is None
    with pytest.raises(Refusal, match="EXPORT_UNAVAILABLE"):
        training.preview_or_export(None, case.curator, {"action": "export", "fingerprint": pending["fingerprint"]})

    monkeypatch.setattr(training, "case_with_review", lambda *_args: (replace(case, take_approval_version=None), original, None))
    with pytest.raises(Refusal, match="APPROVAL_REQUIRED"):
        training.preview_or_export(None, case.curator, {"action": "preview"})


def test_whole_take_signoff_adds_only_frozen_unmarked_windows_to_export(monkeypatch):
    from dataclasses import replace
    from services import real_take_reviews as reviews, real_take_training as training

    take = {"id": str(uuid4()), "user_id": str(uuid4()), "principal": str(uuid4())}
    review_id, recording = str(uuid4()), str(uuid4())
    original = {
        "version": 0, "take_id": take["id"], "review_id": review_id, "recording_id": recording,
        "start_ms": 200, "end_ms": 900, "observation": {"kind": "error", "description": "Too fast.", "words": "go now"},
        "nomination": {"picker_evidence": {"rules": "fixture-vv", "library": {"revision": "fixture-library"}}},
    }
    approved = {"version": 1, "review_id": review_id, "approved": {"stamps": {
        "spot": "skip", "exercise": "skip", "note": "skip",
    }}}
    originals = [original, {**original, "review_id": str(uuid4()), "start_ms": 2700, "end_ms": 3300}]
    approved["approved"]["coverage"] = {"review_set": reviews._review_set(originals), "windows": [{
        "snippet_id": "unmarked", "start_ms": 1100, "end_ms": 2600, "fragment": "We are ready.",
    }]}
    events = [*originals, approved]
    case = chat.Case(str(uuid4()), review_id, {}, [], take=take, take_approval_version=1)
    monkeypatch.setattr(training, "case_with_review", lambda *_args: (
        replace(case, coverage=reviews.current_coverage(events)), original, approved,
    ))
    monkeypatch.setattr(training, "speaker_export_identity", lambda *_args: ("train", "spk_fixture"))

    view = training.preview_or_export(None, case.curator, {"action": "preview"})
    [negative] = view["rows"]
    assert view["whole_take_negative_count"] == 1
    assert negative["source"]["snippet_id"] == "unmarked"
    assert negative["target"] == {"decision": "leave_alone"}
    assert negative["provenance"]["label"] == "unmarked_after_whole_take_review"
    assert negative["provenance"]["picker_evidence"]["rules"] == "fixture-vv"

    events.append({**original, "review_id": str(uuid4()), "start_ms": 1400, "end_ms": 1800})
    with pytest.raises(Refusal, match="PREVIEW_CHANGED"):
        training.preview_or_export(None, case.curator, {"action": "export", "fingerprint": view["fingerprint"]})
    assert training.preview_or_export(None, case.curator, {"action": "preview"})["rows"] == []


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

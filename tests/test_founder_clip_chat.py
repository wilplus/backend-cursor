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

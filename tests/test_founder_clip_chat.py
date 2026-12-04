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

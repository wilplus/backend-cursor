"""
STORY: The coach audits a prefilled intervention on the exact reviewed fragment (N736).
OUTCOME: Pick one supported cue, keep the coach's exact example, and retain a decision to reject.
PROVES: test_exact_proposal_uses_one_supported_picker_cue,
    test_narrowed_or_missed_clip_starts_from_its_own_words,
    test_signed_exact_pause_preview_cannot_be_substituted_and_survives_text_edit,
    test_rejection_requires_reason_and_keeps_example_out_of_active_revision.
"""
import base64

import numpy as np
import pytest

from config import Config
from services import real_take_interventions as interventions, real_take_reviews, vv_suite
from services.refusal import Refusal

WORDS = [
    {"text": "Here's", "start_ms": 1000, "end_ms": 1280},
    {"text": "the", "start_ms": 1300, "end_ms": 1400},
    {"text": "decision.", "start_ms": 1800, "end_ms": 2300},
]
SCOPE = ["curator", "take", "recording", "grant", "review", "1"]


@pytest.mark.parametrize(("cue", "delta", "tool", "direction"), [
    ("speech_rate_wpm", 2, "sniper", "slower"),
    ("pause_share", 2, "pause", "shorten"),
    ("loudness_end_drop_db", -2, "loudness", "hold_ending"),
    ("pitch_range_st", -2, "pitch", "more_variation"),
])
def test_exact_proposal_uses_one_supported_picker_cue(cue, delta, tool, direction):
    nomination = {"relation": "exact", "suggestion": {"cues": ["not_supported", cue]}}
    draft = interventions.propose(WORDS, nomination, {cue: delta})
    plan = draft["exercise"]
    assert draft["cue"] == cue
    assert (plan["tool"], plan["direction"]) == (tool, direction)
    assert plan["line"] == "Here's the decision."
    assert plan["instruction"] and plan["goal"] and draft["appraisal"]
    assert plan["pause_after"] == (2 if tool == "pause" else None)


def test_narrowed_or_missed_clip_starts_from_its_own_words():
    nomination = {"relation": "narrowed", "rewrite": "This was written for the wider clip.",
                  "suggestion": {"cues": ["speech_rate_wpm"]}}
    for source in (nomination, None):
        draft = interventions.propose(WORDS[1:], source, {"speech_rate_wpm": 2})
        assert draft["rewrite"] == ""
        assert draft["cue"] is None
        assert draft["exercise"]["tool"] == "rehearse"
        assert draft["exercise"]["line"] == "the decision."


def test_signed_exact_pause_preview_cannot_be_substituted_and_survives_text_edit(monkeypatch):
    monkeypatch.setattr(Config, "SUPABASE_JWT_SECRET", "synthetic-test-secret")
    rate = vv_suite.SAMPLE_RATE
    monkeypatch.setattr(vv_suite, "_recording_pcm", lambda _: np.full(3 * rate, 0.1, dtype=np.float32))
    nomination = {"relation": "exact", "suggestion": {"cues": ["pause_share"]}}
    plan = interventions.propose(WORDS, nomination, {"pause_share": -2})["exercise"]
    media = interventions.preview({"exercise": plan}, SCOPE, {"url": "https://example.test/clip"}, 1000, 2300, WORDS)
    assert media["content_type"] == "audio/wav"
    assert len(base64.b64decode(media["audio"])) == 44 + 2 * (13 * rate // 10 + rate // 3)

    admission = {"exercise": plan, "decision": "approve", "reason": "", "example": media}
    saved = interventions.approved(admission, SCOPE, len(WORDS))
    assert saved["example"]["audio"] == media["audio"]
    assert "receipt" not in saved["example"]
    assert interventions.public_approved({"intervention": saved})["intervention"] == {
        "decision": "approve", "reason": "", "exercise": plan, "has_example": True,
    }

    for scope, change in [(SCOPE[:-1] + ["2"], plan), (SCOPE, {**plan, "line": "Different words."})]:
        with pytest.raises(Refusal) as failure:
            interventions.approved({**admission, "exercise": change}, scope, len(WORDS))
        assert failure.value.status == 409

    correction = {**saved, "exercise": {**plan, "goal": "Finish the thought before moving on."}}
    correction.pop("example")
    real_take_reviews._keep_example(correction, {"intervention": saved})
    assert correction["example"] == saved["example"]


def test_rejection_requires_reason_and_keeps_example_out_of_active_revision():
    plan = interventions.propose(WORDS, None)["exercise"]
    admission = {"exercise": plan, "decision": "reject", "reason": ""}
    with pytest.raises(Refusal):
        interventions.approved(admission, SCOPE, len(WORDS))
    rejected = interventions.approved({**admission, "reason": "The original already works."}, SCOPE, len(WORDS))
    assert real_take_reviews._rejected({"approved": {"intervention": rejected}})
    assert "example" not in rejected

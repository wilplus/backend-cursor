"""
STORY    As a speaker, I can record immediately and build a private voice reference from my speech.
OUTCOME
  O1  Older clients can record with an empty baseline or an unfinished legacy setup.
  O2  A sample contributes only measured vocal cues and usable spoken time.
  O3  Feedback compares the moment with existing speaker evidence when available.
  O4  Ordinary chat is available from the first turn and may enter appraisal or evaluation.
PROVES   O1 -> test_recording_is_available_even_with_no_voice_reference_or_an_old_pending_report
         O2 -> test_warmup_counts_measured_voice_only, test_segment_only_fallback_is_speech_with_a_conservative_cap
         O3 -> test_a_moment_is_read_against_the_stored_baseline
         O4 -> test_the_mode_follows_the_event
WHY      N734 removes the voice setup questions from recording and chat.
"""
from types import SimpleNamespace

import pytest

from services.chat_mode import resolve
from services.moment_picker_vv import deviations
from services.vv_baseline import blank, normalise, ready, screen, warmup_evidence


def _suite(rate):
    return {"vocal": {"speech_rate_wpm": rate, "pitch_mean_st": 10, "loudness_sd_db": 4},
            "verbal": {"fillers_per_100": 1}}


def _record(seconds, rate=120):
    return {**blank(), "speech_seconds": seconds, "cues": {
        key: {"mean": mean, "sd": 1} for key, mean in _suite(rate)["vocal"].items()
    }}


def test_sixty_seconds_with_cues_is_ready():
    assert ready(_record(59.9)) is False
    assert ready(_record(60)) is True
    missed = {**_record(60), "cues": {}}
    assert ready(missed) is False


@pytest.mark.parametrize("transcript", ["I spoke to the team", "Rozmawiałem z zespołem"])
def test_warmup_counts_measured_voice_only(transcript):
    suite = _suite(120)
    suite["vocal"]["duration_s"] = 35
    analysis = {
        "transcript": transcript, "duration_ms": 35_000,
        "metrics": {"voiced_duration_sec": 25, "vv": suite},
        "verbal_cues": {"words": [
            {"word": "first", "start": 1, "end": 2},
            {"word": "overlap", "start": 1.9, "end": 2.5},
            {"word": "last", "start": 8, "end": 8.75},
        ]},
    }
    evidence = warmup_evidence(analysis)
    assert evidence["seconds"] == 2.25
    assert evidence["cues"]["speech_rate_wpm"] == 120
    assert "fillers_per_100" not in evidence["cues"]
    assert warmup_evidence({**analysis, "transcript": "Pomiń"}) is None
    assert warmup_evidence({**analysis, "transcript": ""}) is None
    assert warmup_evidence({**analysis, "verbal_cues": {}}) is None
    assert warmup_evidence({**analysis, "metrics": {"vv": _suite(120)}}) is None


def test_segment_only_fallback_is_speech_with_a_conservative_cap():
    suite = _suite(120)
    suite["vocal"]["duration_s"] = 35
    result = warmup_evidence({
        "transcript": "Hello team",
        "metrics": {"voiced_duration_sec": 25, "vv": suite},
        "verbal_cues": {"speech_segments": [{"word": "Hello team", "start": 0, "end": 20}]},
    })
    assert result["seconds"] == 3.0


def test_recording_is_available_even_with_no_voice_reference_or_an_old_pending_report():
    assert screen(SimpleNamespace(), "owner")["recording_locked"] is False
    old = {**_record(30), "setup_sample": {"turn": "old-turn", "energy": "high"}}
    store = SimpleNamespace(get_user_vv_baseline=lambda _: old)
    assert screen(store, "owner") == {"ready": False, "progress": .5, "recording_locked": False}


def test_a_moment_is_read_against_the_stored_baseline():
    record = _record(70, rate=100)
    moved = normalise(_suite(150), record)
    assert moved["speech_rate_wpm"] > 0
    suites = {str(i): _suite(100 + i) for i in range(3)}
    assert deviations(suites) == {}
    assert deviations(suites, record)


def test_the_mode_follows_the_event():
    assert resolve(appraisal=False, question="hello") == "coach"
    assert resolve(appraisal=True, question="hello") == "appraisal"
    assert resolve(appraisal=True, question="Is it working?") == "evaluative"

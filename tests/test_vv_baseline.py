"""
STORY    As a new speaker, I want a baseline of my own voice from a short
         neutral chat, so that later takes are compared with me.
OUTCOME
  O1  Sixty seconds of speech with a few cues is ready. Less is not.
  O2  Only an authorized, measured spoken answer can advance the warm-up.
  O3  A moment is read against that baseline. Without one, the take's own
      middle is used, and a library pair is not rewritten.
  O4  Small talk is the mode until a baseline and a recording both exist.
      Asking whether it is working switches to evaluative.
PROVES   O1 -> test_sixty_seconds_with_cues_is_ready
         O2 -> test_warmup_counts_measured_voice_only, test_a_skip_keeps_the_current_question,
               test_segment_only_fallback_is_speech_with_a_conservative_cap
         O3 -> test_a_moment_is_read_against_the_stored_baseline
         O4 -> test_the_mode_follows_the_event
WHY      N718. The warm-up is the speaker's own voice, not a score.
"""
from services.chat_mode import resolve
from services.moment_picker_vv import deviations
from types import SimpleNamespace

import pytest

from services import warmup_chat
from services.vv_baseline import SETUP_REFS, blank, normalise, progress, ready, screen, setup_can_record, setup_ready, warmup_evidence
from services.warmup_chat import one_question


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
    assert progress(missed) < 1
    assert progress(_record(60)) == .2
    assert not setup_ready(_record(300))
    full = {**_record(300), **{key: {"cues": {"pitch_mean_st": 12}} for key in SETUP_REFS}}
    assert setup_ready(full) and progress(full) == 1
    assert setup_ready({**_record(60), "version": "vv-1"})
    assert setup_can_record({**_record(25), "setup_continued": True})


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


@pytest.mark.parametrize(("language", "word"), [("en", "Skip"), ("pl", "Pomiń")])
def test_a_skip_keeps_the_current_question(monkeypatch, language, word):
    store = SimpleNamespace(get_user_vv_baseline=lambda _: _record(30))
    monkeypatch.setattr(warmup_chat, "has_earlier_takes", lambda *_: False)
    monkeypatch.setattr(warmup_chat, "_ask", lambda *_: pytest.fail("this answer did not advance"))
    question = warmup_chat.OPENER[language]
    history = [{"role": "assistant", "content": question}]
    reply = warmup_chat.for_turn(store, "owner", None, word, history, language, topic=None)
    assert reply["answer"] == question
    assert reply["row_metadata"]["vv_warmup"] == {"ready": False, "progress": 0.1}


@pytest.mark.parametrize("language", ["pl", "en"])
def test_saved_speech_opens_private_reports_before_any_next_question(monkeypatch, language):
    from services import lounge_voice_reply

    seconds = 40
    report = {"turn": "turn"}

    def sample():
        refs = {key: {"cues": {"pitch_mean_st": 12}} for key in SETUP_REFS} if seconds >= 300 else {}
        return {**_record(seconds), **refs, "setup_sample": report}

    store = SimpleNamespace(get_user_vv_baseline=lambda _: sample(),
                            takes=SimpleNamespace(v2_list_user_lab_sessions=lambda *_args, **_kwargs: []))
    monkeypatch.setattr(warmup_chat, "announce_ready", lambda *_: None)
    transcript = "Rozmawiałem z zespołem" if language == "pl" else "I spoke to the team"
    monkeypatch.setattr(lounge_voice_reply, "read_attempt", lambda *_: ({}, {
        "transcript": transcript, "language": language, "warmup": {"seconds": 30},
    }))
    monkeypatch.setattr(warmup_chat, "_ask", lambda *_: pytest.fail("the recording should not prompt a story follow-up"))
    reply = warmup_chat.for_turn(store, "owner", "turn", "edited words", [], language, topic=None)
    assert reply["answer"] == warmup_chat.FELT_ENERGY[language]
    assert reply["row_metadata"]["vv_setup_receipt"] is True
    assert reply["row_metadata"]["vv_warmup"]["ready"] is False
    assert screen(store, "owner")["report"] == {"turn": "turn", "kind": "energy"}
    assert not screen(store, "owner")["can_continue"]

    seconds = 300
    report["energy"] = "high"
    pending = screen(store, "owner")
    assert pending["report"] == {"turn": "turn", "kind": "feeling"}
    assert pending["recording_locked"] and not pending["can_continue"]

    report["feeling"] = "mixed"
    assert screen(store, "owner")["report"] is None
    assert not screen(store, "owner")["recording_locked"]
    reply = warmup_chat.for_turn(store, "owner", "turn", transcript, [], language, topic=None)
    assert reply["answer"] == warmup_chat.READY[language]
    assert reply["row_metadata"]["vv_warmup"] == {"ready": True, "progress": 1.0}

    seconds = 40
    assert screen(store, "owner")["can_continue"]


def test_a_moment_is_read_against_the_stored_baseline():
    record = _record(70, rate=100)
    moved = normalise(_suite(150), record)
    assert moved["speech_rate_wpm"] > 0
    suites = {str(i): _suite(100 + i) for i in range(3)}
    assert deviations(suites) == {}
    assert deviations(suites, record)


def test_the_mode_follows_the_event():
    assert resolve(has_baseline=False, session_has_recording=False,
                   appraisal=False, question="hello", has_earlier_takes=False) == "small_talk"
    assert resolve(has_baseline=False, session_has_recording=False,
                   appraisal=False, question="hello", has_earlier_takes=True) == "coach"
    assert resolve(has_baseline=True, session_has_recording=True,
                   appraisal=False, question="hello") == "coach"
    assert resolve(has_baseline=True, session_has_recording=True,
                   appraisal=True, question="hello") == "appraisal"
    assert resolve(has_baseline=True, session_has_recording=True,
                   appraisal=False, question="Is it working?") == "evaluative"
    assert one_question("One two three? And another?") == "One two three?"


def test_a_corrupt_file_cannot_unlock_partial_setup(monkeypatch):
    from services import audio_metrics, lounge_voice_reply, vv_baseline
    from services.refusal import Refusal

    monkeypatch.setattr(vv_baseline, "recording_locked", lambda *_: True)
    monkeypatch.setattr(lounge_voice_reply, "read_attempt", lambda *_: None)
    monkeypatch.setattr(audio_metrics, "decode_audio_to_pcm", lambda *_, **__: None)
    monkeypatch.setattr(vv_baseline, "save", lambda *_, **__: pytest.fail("a corrupt upload counted as an attempt"))
    with pytest.raises(Refusal) as invalid:
        lounge_voice_reply.save_setup_upload(object(), object(), "owner", b"broken", "audio/mpeg", "bad.mp3", "en")
    assert invalid.value.body["code"] == "INVALID_AUDIO"


def test_uploaded_voice_keeps_only_distinct_relative_energy_windows(monkeypatch):
    import numpy as np

    from services import audio_metrics, vv_suite
    from services.vv_baseline import upload_energy_references

    rate = audio_metrics.SAMPLE_RATE
    monkeypatch.setattr(audio_metrics, "decode_audio_to_pcm", lambda *_, **__: np.zeros(rate * 80))
    levels = iter([(-4, 34, 90), (0, 40, 120), (0, 40, 120), (4, 46, 150)])

    def measure(*_):
        pitch, loudness, pace = next(levels)
        return {"vocal": {"pitch_mean_st": pitch, "loudness_mean_db": loudness, "speech_rate_wpm": pace}}

    monkeypatch.setattr(vv_suite, "measure", measure)
    words = [{"word": "sample", "start": start, "end": start + .8} for start in range(80)]
    references = upload_energy_references(b"fixture", {"language": "en", "verbal_cues": {"words": words}}, "source")
    assert {name: data["start_s"] for name, data in references.items()} == {"energy_low": 0, "energy_high": 60}
    assert all(data["message_id"] == "source" for data in references.values())

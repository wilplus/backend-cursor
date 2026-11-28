"""
STORY: A presentation take keeps a VV suite on every moment, and a chat
    try-it says which suite the attempt sits with.
OUTCOME: The take's scoring pass measures the suite from the audio it
    already has and does not score memorable moments. The reply names the
    nearer suite in words.
PROVES: test_a_presentation_take_measures_every_moment,
    test_a_presentation_moment_keeps_its_words_and_suite,
    test_a_chat_try_keeps_the_suite_the_match_reads,
    test_a_try_it_says_which_suite_it_sits_with.
"""
from unittest.mock import Mock, patch

import numpy as np

from services.chat_practice import suite_place, _suite_sentence
from services.recording_feedback_scoring import join_recording_feedback, score_recording_feedback
from services.recording_persistence import _piece_metrics
from services.recording_state import RecordingState


def _state():
    rate = 16000
    tone = (0.2 * np.sin(2 * np.pi * 180 * np.arange(rate * 3) / rate)).astype(np.float32)
    piece = {"start_ms": 0, "dur_ms": 3000, "transcript": "We start in March.", "metrics": {}, "idx": 1}
    return RecordingState(
        session_id="take", user_id="speaker", recording_id="rec", audio_bytes=b"",
        filename="take.webm", session_context={}, parent_audio_url="mem",
        recording_kind="spoken", paired_session_id=None, run_analytics=True,
        transcription_language="en", signal=tone, analyzed_pieces=(piece,),
    )


def test_a_presentation_take_measures_every_moment():
    scored = score_recording_feedback(_state())
    suite = scored.vv_suites[0]
    assert suite["version"] == "vv-1"
    assert suite["vocal"] and suite["verbal"]["words"]
    assert scored.stickiness == ()
    assert scored.slide_scores == ()


def test_a_presentation_moment_keeps_its_words_and_suite():
    """The suite is written onto the moment the picker and the intervention
    match read, with the words Whisper returned."""
    state = _state()
    scored = score_recording_feedback(state)
    joined = join_recording_feedback(state, scored)
    piece = joined.analyzed_pieces[0]
    stored = _piece_metrics(joined, 0, piece)
    assert piece["transcript"] == "We start in March."
    assert stored["vv"]["version"] == "vv-1"
    assert stored["vv"]["verbal"]["words"]
    assert stored["recording_kind"] == "spoken"


def test_a_chat_try_keeps_the_suite_the_match_reads():
    """The small mic's try after an intervention keeps a transcript and a VV
    suite on the attempt the reply compares."""
    from services.chat_practice import REPLY_ID
    from services.chat_voice_attempt import analyze

    tone = _state().signal
    with (patch("services.audio_metrics.decode_audio_to_pcm", return_value=tone),
          patch("services.audio_metrics.analyze_pcm_window", return_value={"voiced_duration_sec": 2, "wpm": 120}),
          patch("services.voice_confidence.enabled", return_value=False)):
        heard = analyze(Mock(), "speaker", b"audio", {
            "transcript": "We start in March.", "duration_ms": 2000, "language": "en",
            "words": [{"word": "We", "start": 0.1, "end": 0.4}],
            REPLY_ID: "00000000-0000-4000-8000-000000000099",
        })
    assert heard["transcript"] == "We start in March."
    assert heard["metrics"]["vv"]["version"] == "vv-1"
    assert heard["metrics"]["vv"]["verbal"]["words"]


def test_a_try_it_says_which_suite_it_sits_with():
    moment = {"version": "vv-1", "vocal": {"speech_rate_wpm": 180, "pause_share": 0.2, "pitch_mean_st": 10}}
    right = {"version": "vv-1", "vocal": {"speech_rate_wpm": 120, "pause_share": 0.05, "pitch_mean_st": 8}}
    attempt = {"version": "vv-1", "vocal": {"speech_rate_wpm": 124, "pause_share": 0.06, "pitch_mean_st": 8}}
    assert suite_place(attempt, moment, right) == "right"
    original = {"metrics": {"vv": moment, "intervention": {"vv": right}}}
    heard = {"metrics": {"vv": attempt}}
    assert _suite_sentence(heard, original, "en") == "That sits with the right way."
    assert _suite_sentence({"metrics": {"vv": moment}}, original, "pl").startswith("To nadal")

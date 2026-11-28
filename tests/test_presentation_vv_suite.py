"""
STORY: A presentation take keeps a VV suite on every moment, and a chat
    try-it says which suite the attempt sits with.
OUTCOME: The take's scoring pass measures the suite from the audio it
    already has and does not score memorable moments. The reply names the
    nearer suite in words.
PROVES: test_a_presentation_take_measures_every_moment,
    test_a_try_it_says_which_suite_it_sits_with.
"""
import numpy as np

from services.chat_practice import suite_place, _suite_sentence
from services.recording_feedback_scoring import score_recording_feedback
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


def test_a_try_it_says_which_suite_it_sits_with():
    moment = {"version": "vv-1", "vocal": {"speech_rate_wpm": 180, "pause_share": 0.2, "pitch_mean_st": 10}}
    right = {"version": "vv-1", "vocal": {"speech_rate_wpm": 120, "pause_share": 0.05, "pitch_mean_st": 8}}
    attempt = {"version": "vv-1", "vocal": {"speech_rate_wpm": 124, "pause_share": 0.06, "pitch_mean_st": 8}}
    assert suite_place(attempt, moment, right) == "right"
    original = {"metrics": {"vv": moment, "intervention": {"vv": right}}}
    heard = {"metrics": {"vv": attempt}}
    assert _suite_sentence(heard, original, "en") == "That sits with the right way."
    assert _suite_sentence({"metrics": {"vv": moment}}, original, "pl").startswith("To nadal")

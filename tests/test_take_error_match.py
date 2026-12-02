"""
STORY: After a take, the chat names the moment that fits a named error and
    says whether a try moved toward its right way.
OUTCOME: The closest moment is chosen from the VV suites. The stored number
    says how far the attempt moved, and the reply says closer or further.
PROVES: test_the_closest_moment_is_named,
    test_a_try_stores_how_far_it_moved_and_says_closer_or_further.
"""
from services.take_error_match import choose, movement, reading_line


def _suite(pace: float) -> dict:
    return {"version": "vv-1", "vocal": {
        "speech_rate_wpm": pace, "pause_share": 0.2, "pitch_mean_st": 8.0,
    }, "verbal": {}}


def test_the_closest_moment_is_named():
    error = {"session_id": "e", "pattern": "Rushing", "role": "error",
             "clips": [{"vv": _suite(180), "words": "We rush."}]}
    right = {"session_id": "r", "pattern": "Rushing", "role": "correct", "pair_of": "e",
             "clips": [{"vv": _suite(120), "words": "We start."}]}
    moment = _suite(176)
    usual = {"speech_seconds": 60, "cues": {
        cue: {"mean": value, "sd": 0} for cue, value in _suite(120)["vocal"].items()
    }}
    chosen = choose({"m1": moment}, [error, right], usual)
    assert chosen is not None
    assert chosen["snippet_id"] == "m1"
    assert chosen["pattern"] == "Rushing"
    assert choose({"m1": moment}, [error, right]) is None
    assert choose({"m1": _suite(70)}, [error, right], usual) is None


def test_a_try_stores_how_far_it_moved_and_says_closer_or_further():
    error, right = _suite(180), _suite(120)
    closer = movement(_suite(130), error, right)
    further = movement(_suite(200), error, right)
    assert closer is not None and closer["reading"] == "closer" and closer["moved"] > 0
    assert further is not None and further["reading"] == "further" and further["moved"] < 0
    assert reading_line(closer, "en") == "That moved closer to the right way."
    assert reading_line(further, "en") == "That moved further from the right way."
    assert "130" not in reading_line(closer, "en")
    assert movement(_suite(40), error, right)["reading"] == "further"
    assert movement(_suite(150), _suite(125), right, paired_error=error)["reading"] == "further"

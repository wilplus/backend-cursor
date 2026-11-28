"""
STORY: The founder asks for the right way of a labelled corpus clip, and the
    app builds it from the closest acted pair (N712).
OUTCOME: Directions from a pair have the right signs. The Praat guide on a
    synthetic clip is slower and longer when asked. A longer, hedgier rewrite
    is refused.
PROVES: test_directions_from_a_pair_have_the_right_signs,
    test_the_praat_guide_is_slower_and_longer_when_asked,
    test_a_longer_hedgier_line_is_refused.
"""
import numpy as np

from services import intervention_vv as iv
from services.vv_suite import SAMPLE_RATE, vocal


def _suite(pace, pauses, hedges=2.0, fillers=1.0, pitch_range=4.0, end=-5.0):
    return {"vocal": {"articulation_rate_wpm": pace, "pause_share": pauses, "pitch_range_st": pitch_range,
                      "pitch_end_slope": end, "loudness_end_drop_db": 1.0},
            "verbal": {"hedges_per_100": hedges, "fillers_per_100": fillers}}


def _voice(seconds=3.0, hz=140.0):
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return (0.25 * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_directions_from_a_pair_have_the_right_signs():
    plan = iv.directions(_suite(210, 0.02, hedges=4, fillers=3, pitch_range=2, end=4),
                         _suite(150, 0.16, hedges=1, fillers=0, pitch_range=6, end=-6), 1.0)
    assert plan["pace_ratio"] < 1
    assert plan["pause_share"] > 0
    assert plan["pitch_range_st"] > 0
    assert plan["pitch_end_sign"] < 0
    assert plan["loudness_end_drop_db"] == 0
    assert plan["hedges_per_100"] < 0 and plan["fillers_per_100"] < 0
    assert iv.verbal_moves(plan) is True


def test_the_praat_guide_is_slower_and_longer_when_asked():
    sig = _voice()
    guided = iv.guide(sig, {"pace_ratio": 0.7, "pause_share": 0.12, "pitch_range_st": 2.0, "pitch_end_sign": -1.0},
                      [{"word": "we", "start": 0.2, "end": 0.6}, {"word": "start.", "start": 1.4, "end": 2.4}])
    assert guided is not None and len(guided) > len(sig)
    before, after = vocal(sig, words=8), vocal(guided, words=8)
    assert after["articulation_rate_wpm"] < before["articulation_rate_wpm"]


def test_a_longer_hedgier_line_is_refused():
    original = "We start in March."
    assert iv.line_ok(original, "I think we kind of start in March, and maybe later too, perhaps.", "en") is False
    assert iv.rewrite_line(original, "Rushing", [("Um we start.", "We start.")], "en",
                           lambda _messages: "I think we kind of start in March, perhaps, maybe, sort of later.") is None

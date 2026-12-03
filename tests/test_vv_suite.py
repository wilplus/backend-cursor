"""
STORY: The founder records an acted error and the same line said correctly,
    and each utterance is measured with the same vocal and verbal cues (N709).
OUTCOME: Every utterance gets the VV suite: pitch, voice quality, loudness,
    voice colour and fluency from the audio; fillers, hedges, repairs and the
    other powerless-language cues from the words. A clip is measured once.
PROVES: test_one_utterance_gets_both_halves_of_the_suite,
    test_a_pause_and_a_fading_ending_are_read_as_such,
    test_a_clip_is_measured_once_and_kept,
    test_an_acted_moment_stores_the_suite_with_its_words.
"""
from unittest.mock import Mock, patch

import numpy as np

from services import vv_suite

SR = vv_suite.SAMPLE_RATE


def _voice(seconds=3.0, hz=130.0):
    t = np.arange(int(SR * seconds)) / SR
    return (0.3 * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_one_utterance_gets_both_halves_of_the_suite():
    suite = vv_suite.measure(_voice(), "Yyy, myślę, że to jest chyba bardzo ważne, prawda? To to jest ważne.", "pl")
    assert suite["version"] == "vv-1"
    vocal, verbal = suite["vocal"], suite["verbal"]
    for cue in ("pitch_mean_st", "pitch_range_st", "pitch_end_slope", "jitter_local", "shimmer_local",
                "hnr_db", "f1_hz", "loudness_mean_db", "alpha_ratio_db", "hammarberg_db", "mfcc1",
                "speech_rate_wpm", "articulation_rate_wpm", "pause_count"):
        assert cue in vocal, cue
    assert abs(vocal["pitch_mean_st"] - 12 * np.log2(130 / 27.5)) < 0.5
    assert (verbal["fillers"], verbal["hedges"], verbal["tag_questions"], verbal["intensifiers"],
            verbal["repetitions"]) == (1, 2, 1, 1, 1)
    english = vv_suite.verbal("Um, I think it's kind of important, right? I mean, really important.", "en")
    assert (english["fillers"], english["hedges"], english["self_repairs"], english["tag_questions"]) == (1, 2, 1, 1)


def test_a_pause_and_a_fading_ending_are_read_as_such():
    steady = _voice(4.0)
    paused = steady.copy()
    paused[SR * 2:int(SR * 2.6)] = 0
    fading = steady * np.linspace(1.0, 0.1, len(steady)).astype(np.float32)
    a, b, c = (vv_suite.vocal(sig, words=10) for sig in (steady, paused, fading))
    assert a["pause_count"] == 0 and b["pause_count"] == 1
    assert b["articulation_rate_wpm"] > b["speech_rate_wpm"]
    assert c["loudness_end_drop_db"] < a["loudness_end_drop_db"] - 3


def test_a_clip_is_measured_once_and_kept():
    database = Mock()
    snippet = {"id": "clip", "metrics": {"wpm": 120}, "transcript": "We start in March."}
    with patch.object(vv_suite, "_clip_pcm", return_value=_voice(2.0)) as read:
        suite = vv_suite.for_clip(database, snippet, "en")
        kept = database.update_snippet_metrics_blob.call_args.args[1]
        assert kept["wpm"] == 120 and kept["vv"] == suite
        assert vv_suite.for_clip(database, {**snippet, "metrics": kept}, "en") == suite
        assert read.call_count == 1


def test_an_acted_moment_stores_the_suite_with_its_words():
    """An acted moment, mistake or right way, keeps its transcript and a VV
    suite on the clip the moment picker reads. The audio is the one already
    decoded. Nothing is downloaded."""
    database = Mock()
    snippet = {"id": "clip", "transcript": "We start in March.", "start_offset_ms": 0,
               "duration_ms": 2000, "metrics": {"wpm": 120}}
    with patch.object(vv_suite, "_recording_pcm") as downloaded:
        vv_suite.store_signal(database, [snippet], _voice(2.0), "en")
    assert downloaded.call_count == 0
    blob = database.update_snippet_metrics_blob.call_args.args[1]
    assert blob["wpm"] == 120
    assert blob["vv"]["version"] == "vv-1"
    assert blob["vv"]["vocal"] and blob["vv"]["verbal"]["words"]
    assert snippet["transcript"] == "We start in March."


def test_polish_modal_verb_and_conditional_are_ordinary_words():
    ordinary = vv_suite.verbal("On może przyjść. Gdyby padało, zostaniemy w domu.", "pl")
    assert (ordinary["hedges"], ordinary["politeness"]) == (0, 0)
    marked = vv_suite.verbal("Być może przyjdzie. Czy mógłbym prosić o termin?", "pl")
    assert (marked["hedges"], marked["politeness"]) == (1, 1)


def test_cached_polish_counts_refresh_from_words_without_reading_audio():
    db = Mock()
    old = {"version": "vv-1", "vocal": {"pitch_mean_st": 7}, "verbal": {"hedges": 1}}
    snippet = {"id": "clip", "metrics": {"vv": old}, "transcript": "On może przyjść."}
    with patch.object(vv_suite, "_clip_pcm", side_effect=AssertionError("unexpected audio read")):
        refreshed = vv_suite.for_clip(db, snippet, "pl")
        assert refreshed["verbal"]["hedges_per_100"] == 0 and refreshed["vocal"] == old["vocal"]
        snippet["metrics"] = db.update_snippet_metrics_blob.call_args.args[1]
        assert vv_suite.for_clip(db, snippet, "pl") == refreshed
    db.update_snippet_metrics_blob.assert_called_once()

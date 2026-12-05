"""
STORY: The founder's Act it pairs teach the moment picker what each error
    looks like, and it suggests which corpus moment shows which error (N710).
OUTCOME: A pair's signature is the error minus the right way; a corpus clip is
    read against its own speaker; a clip that deviates the way a signature
    points is suggested as that error with the cues that pulled it there; an
    ordinary clip, or a recording too short to have a usual, gets nothing.
PROVES: test_a_moment_that_deviates_like_a_pair_is_suggested_as_its_error,
    test_ordinary_moments_and_short_recordings_get_nothing,
    test_the_kept_moment_is_the_one_the_pair_uses.
"""
from services import moment_picker_vv as picker


def _suite(pace, pauses, hedges=1.0, pitch_range=4.0):
    return {"vocal": {"articulation_rate_wpm": pace, "speech_rate_wpm": pace * 0.8, "pause_share": pauses,
                      "pitch_range_st": pitch_range},
            "verbal": {"hedges_per_100": hedges}}


PAIR = [
    {"session_id": "e1", "role": "error", "pattern": "Rushing", "clips": [{"vv": _suite(210, 0.02, pitch_range=2.5)}]},
    {"session_id": "c1", "role": "correct", "pair_of": "e1", "pattern": "Rushing",
     "clips": [{"vv": _suite(150, 0.15, pitch_range=5.0)}]},
]


def _recording(extra):
    usual = {f"u{n}": _suite(150 + n * 2, 0.12 + n * 0.005, hedges=1.0 + n * 0.1) for n in range(7)}
    return {**usual, **extra}


def test_a_moment_that_deviates_like_a_pair_is_suggested_as_its_error():
    sigs = picker.signatures(PAIR)
    assert list(sigs) == ["Rushing"]
    assert sigs["Rushing"][0]["articulation_rate_wpm"] > 0 > sigs["Rushing"][0]["pause_share"]
    recording = _recording({"fast": _suite(215, 0.01, pitch_range=2.0)})
    found = picker.for_recording(recording, PAIR, retain_evidence=True)
    assert found["baseline"] is True and found["errors"] == {"Rushing": 1}
    rushed = found["suggestions"]["fast"]
    assert rushed["pattern"] == "Rushing" and rushed["score"] >= picker.THRESHOLD
    assert "articulation_rate_wpm" in rushed["cues"]

    snapshot = found["evidence"]
    frozen = snapshot["clips"]["fast"]
    assert frozen["measurements"]["articulation_rate_wpm"] == 215
    assert frozen["suggestion"] == rushed
    assert "fast" not in picker.for_recording(recording, [])["suggestions"]
    assert snapshot["library"]["revision"] != picker.for_recording(recording, [], retain_evidence=True)["evidence"]["library"]["revision"]
    comparisons = snapshot["library"]["comparisons"]
    sigs, sources = {}, {}
    for pair in comparisons:
        pattern = pair["pattern"]
        signatures = sigs.setdefault(pattern, [])
        sources[pattern, len(signatures)] = pair["source_pair"]
        signatures.append(pair["signature"])
    assert picker.suggest(frozen["deviation"], sigs, sources=sources) == rushed


def test_the_kept_moment_is_the_one_the_pair_uses():
    slow = {"snippet_id": "a", "vv": _suite(120, 0.2)}
    fast = {"snippet_id": "b", "vv": _suite(220, 0.01)}
    recordings = [
        {"session_id": "e1", "role": "error", "pattern": "Rushing", "snippet_id": "b",
         "clips": [slow, fast]},
        {"session_id": "c1", "role": "correct", "pair_of": "e1", "pattern": "Rushing",
         "clips": [{"snippet_id": "c", "vv": _suite(150, 0.15)}]},
    ]
    sig = picker.signatures(recordings)["Rushing"][0]
    assert sig["articulation_rate_wpm"] > 0


def test_ordinary_moments_and_short_recordings_get_nothing():
    found = picker.for_recording(_recording({}), PAIR)
    assert found["suggestions"] == {}
    short = picker.for_recording({"a": _suite(215, 0.01), "b": _suite(150, 0.12)}, PAIR)
    assert short["baseline"] is False and short["suggestions"] == {}
    library = [{"session_id": f"lib{n}", "role": "error", "pattern": "Other",
                "clips": [{"vv": _suite(148 + n, 0.11)}]} for n in range(7)]
    wider = picker.for_recording({"a": _suite(215, 0.01, pitch_range=2.0)}, [*library, *PAIR])
    assert wider["baseline"] is False and wider["normalisation"] == "library"
    assert wider["suggestions"]["a"]["pattern"] == "Rushing"
    assert picker.for_recording(_recording({"fast": _suite(215, 0.01)}), [])["suggestions"] == {}
    assert picker.suggest({"speech_rate_wpm": 0.1, "pitch_mean_st": 12},
                          {"Rushing": [{"speech_rate_wpm": 1.8, "pitch_mean_st": 0}]}) is None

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


def test_chat_quotes_and_scores_against_the_kept_clips_of_the_winning_pair(monkeypatch):
    from unittest.mock import Mock
    from services import acted_examples, intervention_review, take_error_match, vv_baseline
    from services.chat_practice import META

    def recording(key, role, pace, words, pair_of=None):
        return {"session_id": key, "role": role, "pair_of": pair_of, "pattern": "Rushing",
                "snippet_id": key + "-kept", "clips": [
                    {"snippet_id": key + "-first", "words": "Discarded", "vv": _suite(100)},
                    {"snippet_id": key + "-kept", "words": words, "vv": _suite(pace)}]}

    recordings = [recording("a", "error", 90, ""), recording("b", "correct", 120, "Wrong pair", "a"),
                  recording("c", "error", 180, ""), recording("d", "correct", 125, "Keep this", "c")]
    usual = {"speech_seconds": 60, "cues": {
        cue: {"mean": value, "sd": 0} for cue, value in _suite(120)["vocal"].items()}}
    db = Mock()
    db.get_snippets_by_session.return_value = [{"id": "m", "metrics": {"vv": _suite(176)}}]
    db.v2_get_session_by_id.return_value = {}
    monkeypatch.setattr(acted_examples, "listing", lambda *_: {"recordings": recordings})
    monkeypatch.setattr(intervention_review, "evidence", lambda *_: [])
    monkeypatch.setattr(vv_baseline, "load", lambda *_: usual)
    monkeypatch.setattr(vv_baseline, "mark_appraisal", lambda *_: None)
    monkeypatch.setattr("services.ai_page.skipped_ids", lambda *_: {"m"})
    assert not take_error_match.announce(db, "user", "take", "arc")
    db.insert_lounge_messages.assert_not_called()
    monkeypatch.setattr("services.ai_page.skipped_ids", lambda *_: set())
    assert take_error_match.announce(db, "user", "take", "arc")
    message = db.insert_lounge_messages.call_args.args[1][0]
    plan = message["metadata"][META]
    assert "Keep this" in message["body"]
    assert plan["words"] == "Keep this"
    assert plan["error_vv"] == _suite(180) and plan["right_vv"] == _suite(125)
    assert plan["source_pair"] == {"error_session_id": "c", "right_session_id": "d",
                                   "error_snippet_id": "c-kept", "right_snippet_id": "d-kept"}
    assert plan["original_vv"] == _suite(176)

    # Reprocessing the source clip later must not move this offer's baseline.
    from services.chat_practice import _right_way_try
    _, result = _right_way_try(
        plan, {"metrics": {"vv": _suite(125)}}, {"metrics": {"vv": _suite(140)}},
        "en", message["metadata"]["coach_moment"],
    )
    assert result["vv_movement"]["reading"] == "closer"

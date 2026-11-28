"""
STORY: The founder reviews the intervention of a labelled corpus clip, and
    the app keeps the chain from the moment to the right way (N713).
OUTCOME: Approve and correct keep the audio, its VV suite and the matched
    pair. Reject keeps the reason. An approved clip can be read as a pair.
PROVES: test_approve_keeps_the_chain_and_reject_keeps_the_reason,
    test_an_approved_intervention_can_be_read_as_a_pair.
"""
import numpy as np

from services import intervention_review as review
from services.vv_suite import SAMPLE_RATE


class _DB:
    def __init__(self, metrics):
        self.saved = None
        self.metrics = metrics

    def update_snippet_metrics_blob(self, _snippet, metrics):
        self.saved = metrics
        return True


def _clip():
    return {"id": "clip-1", "metrics": {"vv": {"version": "vv-1", "vocal": {"articulation_rate_wpm": 200}}}}


def _pair():
    def rec(role, pace):
        return {"session_id": f"s-{role}", "snippet_id": f"c-{role}", "pattern": "Rushing", "role": role,
                "pair_of": "s-error" if role == "correct" else None,
                "clips": [{"snippet_id": f"c-{role}", "vv": {"vocal": {"articulation_rate_wpm": pace},
                                                             "verbal": {}}, "words": "We start."}]}
    return [rec("error", 210), rec("correct", 140)]


def test_approve_keeps_the_chain_and_reject_keeps_the_reason(monkeypatch):
    stored = {}

    def _put(_bucket, key, body, content_type):
        stored["key"] = key
        stored["body"] = body
        stored["type"] = content_type

    monkeypatch.setattr("services.coach_video_storage.default_media_bucket", lambda: "media")
    monkeypatch.setattr("services.coach_video_storage.put_coach_object_bytes", _put)
    monkeypatch.setattr("services.audio_metrics.decode_audio_to_pcm",
                        lambda _audio: np.zeros(SAMPLE_RATE, dtype=np.float32))
    monkeypatch.setattr("services.vv_suite.measure",
                        lambda _sig, _line, _language: {"version": "vv-1", "vocal": {"pause_share": 0.2}})
    db = _DB(_clip()["metrics"])
    kept = review.keep(
        db, _clip(), session="sess-1", pattern="Rushing", deviation={"articulation_rate_wpm": 1},
        recordings=_pair(), language="en", decision="approve", line="We start in March.", reason=None,
        audio=b"RIFFwav", content_type="audio/wav", kept_by="generated")
    assert kept["status"] == "approved" and kept["kept_by"] == "generated"
    assert kept["vv"]["vocal"]["pause_share"] == 0.2
    assert kept["pair"]["error"]["snippet_id"] == "c-error"
    assert kept["pair"]["correct"]["session_id"] == "s-correct"
    assert stored["key"] == "willab_lab/sess-1/intervention_clip-1.wav"
    assert db.saved["vv"]["version"] == "vv-1"
    assert db.saved["intervention"]["audio_key"] == stored["key"]
    refused = review.keep(
        db, _clip(), session="sess-1", pattern="Rushing", deviation={}, recordings=_pair(),
        language="en", decision="reject", line="We start.", reason="Too slow.", audio=None,
        content_type="", kept_by="voice")
    assert refused["status"] == "rejected" and refused["reason"] == "Too slow."
    assert refused["audio_key"] is None and "body" in stored


def test_an_approved_intervention_can_be_read_as_a_pair():
    moment = {"version": "vv-1", "vocal": {"articulation_rate_wpm": 180}}
    saved = {"status": "approved", "pattern": "Rushing", "line": "We start.",
             "vv": {"version": "vv-1", "vocal": {"articulation_rate_wpm": 120}}}
    rows = review.as_recordings("clip-9", moment, saved)
    assert rows[0]["role"] == "error" and rows[0]["clips"][0]["vv"] is moment
    assert rows[1]["role"] == "correct" and rows[1]["pair_of"] == rows[0]["session_id"]
    assert review.as_recordings("clip-9", moment, {"status": "rejected", "vv": saved["vv"]}) == []

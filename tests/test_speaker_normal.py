"""
STORY    As a speaker, my Takes build my own voice reference, and a tremble
         is compared with my usual, never with anyone else's.
OUTCOME
  O1  One official Take with a minute of speech makes the reference ready,
      even when I have never saved a chat voice answer.
  O2  Running the analysis again does not add that Take twice, and erasing
      the Take takes its speech back out.
  O3  A moment flagged as trembling is left out of the reference and of the
      spot normal, and the spot being checked is left out of its own normal.
  O4  A comma gap is read against comma gaps. The same gap sits in a different
      place for two speakers. Fewer than five gaps of a kind cannot be told.
  O5  A reviewer's steady pick is the tremble target. Neither, or no pick,
      uses the voice reference. No measure reaches a speaker.
  O6  An imported recording adds nothing: no voice contribution, no spot
      list and no steady offer. A retry does not either. A Take whose
      session cannot be read does not either.
PROVES   O1 -> test_one_take_with_a_minute_of_speech_is_ready_without_chat
         O2 -> test_rerunning_a_take_does_not_add_it_twice_and_erasing_removes_it
         O3 -> test_a_flagged_moment_and_the_checked_spot_are_left_out
         O4 -> test_a_comma_gap_is_read_against_comma_gaps,
               test_the_same_gap_sits_differently_for_two_speakers,
               test_fewer_than_five_gaps_of_a_kind_cannot_be_told
         O5 -> test_a_steady_pick_is_the_target_and_neither_uses_the_reference,
               test_skips_leave_both_historical_and_same_take_comparisons,
               test_no_measure_reaches_a_speaker
         O6 -> test_an_imported_recording_adds_nothing,
               test_an_unread_session_adds_nothing
WHY      N780. The cause picker reads this speaker's own middle. Chat answers
         still feed the same reference. A training import is someone else's
         voice, even when it is stored under this account. If the session
         cannot be read, the Take does not feed the normal.
"""
from __future__ import annotations

import random
from types import SimpleNamespace

from services.moment_picker_vv import steady_offers
from services.speaker_normal import (
    answer_steady, build_spot_record, capture, forget_take, record_contribution,
    save_spot_list, voice_contribution,
)
from services.vv_baseline import (
    TREMBLE_CUES, fold_contribution, load, percentile, ready, screen, tremble_reference, usual,
)


def _suite(rate=120, **extra):
    vocal = {"speech_rate_wpm": rate, "pitch_mean_st": 10, "hnr_db": 18, "loudness_mean_db": 60, **extra}
    return {"vocal": vocal}


class _Voice:
    """The insert adds the clips once. Deleting the Take subtracts them."""

    def __init__(self):
        self.baselines: dict = {}
        self.contributions: dict = {}
        self.spots: list = []
        self.picks: dict = {}
        self.sessions: dict = {}

    def get_user_vv_baseline(self, user_id):
        return self.baselines.get(str(user_id))

    def insert_take_voice_contribution(self, row):
        take = str(row["take_id"])
        if take in self.contributions:
            return False
        user = str(row["user_id"])
        self.baselines[user] = fold_contribution(self.baselines.get(user), row["contribution"], 1)
        self.contributions[take] = {**row, "applied": True}
        return True

    def delete_take_voice_contribution(self, take_id):
        row = self.contributions.pop(str(take_id), None)
        if not row or not row.get("applied"):
            return False
        user = str(row["user_id"])
        self.baselines[user] = fold_contribution(self.baselines.get(user), row["contribution"], -1)
        return True

    def get_take_voice_contribution(self, take_id):
        return self.contributions.get(str(take_id))

    def insert_take_spot_list(self, row):
        if any(str(item["take_id"]) == str(row["take_id"]) for item in self.spots):
            return False
        self.spots.append(row)
        return True

    def delete_take_spot_list(self, take_id):
        self.spots = [row for row in self.spots if str(row["take_id"]) != str(take_id)]
        return True

    def list_take_spot_lists(self, user_id):
        return [row for row in self.spots if str(row["user_id"]) == str(user_id)]

    def insert_take_steady_pick(self, row):
        take = str(row["take_id"])
        if take in self.picks:
            return False
        self.picks[take] = dict(row)
        return True

    def delete_take_steady_pick(self, take_id):
        self.picks.pop(str(take_id), None)
        return True

    def get_take_steady_pick(self, take_id):
        return self.picks.get(str(take_id))

    def answer_take_steady_pick(self, take_id, answer, picked_by, picked_at):
        row = self.picks.get(str(take_id))
        if not row or row.get("answer"):
            return False
        row["answer"] = answer
        row["agreed"] = answer == row.get("steadier") if answer in {"a", "b"} else False
        row["picked_by"] = picked_by
        row["picked_at"] = picked_at
        return True

    def recent_steady_answers(self, limit):
        answered = [row for row in self.picks.values() if row.get("answer")]
        return answered[-limit:]

    def v2_get_session_by_id(self, take_id):
        return self.sessions.get(str(take_id))


def _clip(identity, rate, words):
    return {"id": identity, "metrics": {"vv": _suite(rate)}}, {identity: words}


def _record(store, user, take, rate, seconds, flagged=()):
    clip, words = _clip(take, rate, [{"word": "speech", "start": 0.0, "end": seconds}])
    contribution = voice_contribution([clip], words, set(flagged))
    assert contribution is not None
    return record_contribution(store, user, take, contribution)


def _gaps(kind, lengths, start=0.0):
    return [{"kind": kind, "seconds": length, "time": start + index} for index, length in enumerate(lengths)]


def _spot(user, take, gaps, created, **extra):
    return {
        "take_id": take, "user_id": user, "spot_version": "spot-1", "official": True,
        "created_at": created, "flagged": [], "gaps": gaps, "stretches": [],
        "syllable_times": [], "fillers": [], "word_times": [], **extra,
    }


def test_one_take_with_a_minute_of_speech_is_ready_without_chat():
    store = _Voice()
    assert _record(store, "speaker", "take-1", 120, 60)
    record = load(store, "speaker")
    assert ready(record) is True
    assert record["speech_seconds"] == 60
    assert record["cues"]["speech_rate_wpm"]["n"] == 1
    assert store.contributions["take-1"]["contribution"]["source"] == "take"


def test_rerunning_a_take_does_not_add_it_twice_and_erasing_removes_it():
    store = _Voice()
    assert _record(store, "speaker", "take-a", 100, 60)
    assert _record(store, "speaker", "take-b", 160, 20)
    assert record_contribution(store, "speaker", "take-a", store.contributions["take-a"]["contribution"]) is False
    kept = load(store, "speaker")
    assert kept["speech_seconds"] == 80
    assert kept["cues"]["speech_rate_wpm"]["n"] == 2
    forget_take(store, "take-a")
    left = load(store, "speaker")
    assert left["speech_seconds"] == 20
    assert left["cues"]["speech_rate_wpm"] == {"n": 1, "mean": 160, "m2": 0, "sd": 0}
    assert "take-a" not in store.contributions


def test_a_flagged_moment_and_the_checked_spot_are_left_out():
    store = _Voice()
    kept, kept_words = _clip("kept", 100, [{"word": "kept", "start": 0.0, "end": 30.0}])
    flagged, flagged_words = _clip("flagged", 200, [{"word": "flagged", "start": 30.0, "end": 60.0}])
    contribution = voice_contribution([kept, flagged], {**kept_words, **flagged_words}, {"flagged"})
    assert [sample["snippet_id"] for sample in contribution["samples"]] == ["kept"]
    assert contribution["samples"][0]["cues"]["speech_rate_wpm"] == 100
    record_contribution(store, "speaker", "take", contribution)
    assert load(store, "speaker")["cues"]["speech_rate_wpm"]["mean"] == 100

    gaps = _gaps("comma", [0.3, 0.3, 0.3, 0.3, 0.3])
    gaps.append({"kind": "comma", "seconds": 4.0, "time": 10.0})
    gaps.append({"kind": "comma", "seconds": 5.0, "time": 20.0})
    save_spot_list(store, _spot(
        "speaker", "take", gaps, "2026-12-01T00:00:00+00:00",
        flagged=[{"start": 9.0, "end": 11.0}],
    ))
    summary = usual(store, "speaker", "comma_gap", take_id="take", leave_out={"start": 19.0, "end": 21.0})
    assert summary["n"] == 5
    assert summary["middle"] == 0.3


def test_a_comma_gap_is_read_against_comma_gaps():
    words = [
        {"word": "Hello", "start": 0.0, "end": 0.4},
        {"word": "team", "start": 0.9, "end": 1.2},
        {"word": "nie", "start": 2.0, "end": 2.5},
        {"word": "siedem", "start": 3.0, "end": 4.0},
    ]
    record = build_spot_record(
        words, [(0.45, 0.8), (1.3, 1.9)], "Hello, team. nie siedem", "pl",
        take_id="take", user_id="speaker", created_at="2026-12-01T00:00:00+00:00",
    )
    assert [gap["kind"] for gap in record["gaps"]] == ["comma", "sentence_end"]
    times = {item["time"]: item["seconds"] for item in record["syllable_times"]}
    assert times[2.0] == 0.5
    assert times[3.0] == 0.5
    assert record["syllable_times"][0]["rough"] is False
    assert record["duration_rough"] is True

    store = _Voice()
    save_spot_list(store, _spot("speaker", "take", _gaps("comma", [0.2] * 5) + _gaps("sentence_end", [1.0] * 5, 10),
                                "2026-12-01T00:00:00+00:00"))
    save_spot_list(store, _spot(
        "speaker", "retry", _gaps("comma", [5.0] * 5), "2026-12-02T00:00:00+00:00", official=False,
    ))
    comma = usual(store, "speaker", "comma_gap", take_id="take")
    sentence = usual(store, "speaker", "sentence_gap", take_id="take")
    retry = usual(store, "speaker", "comma_gap", take_id="retry")
    assert comma["middle"] == 0.2
    assert sentence["middle"] == 1.0
    assert retry["middle"] == 0.2


def test_the_same_gap_sits_differently_for_two_speakers():
    store = _Voice()
    save_spot_list(store, _spot("ada", "ada-take", _gaps("comma", [0.1, 0.1, 0.1, 0.1, 0.5]), "2026-12-01"))
    save_spot_list(store, _spot("ben", "ben-take", _gaps("comma", [0.5, 0.8, 0.9, 1.0, 1.1]), "2026-12-01"))
    ada = percentile(store, "ada", "comma_gap", 0.5, take_id="ada-take")
    ben = percentile(store, "ben", "comma_gap", 0.5, take_id="ben-take")
    assert ada == 0.9
    assert ben == 0.1


def test_fewer_than_five_gaps_of_a_kind_cannot_be_told():
    store = _Voice()
    save_spot_list(store, _spot("speaker", "take", _gaps("comma", [0.2, 0.3, 0.4, 0.5]), "2026-12-01"))
    assert usual(store, "speaker", "comma_gap", take_id="take") is None
    assert percentile(store, "speaker", "comma_gap", 0.4, take_id="take") is None


def test_skips_leave_both_historical_and_same_take_comparisons(monkeypatch):
    from unittest.mock import MagicMock
    from services import ai_page

    store = _Voice()
    store.client = MagicMock()
    safe = [{"snippet_id": str(i), "cues": dict.fromkeys(TREMBLE_CUES, 4.)} for i in range(5)]
    outlier = {"snippet_id": "overlap", "cues": dict.fromkeys(TREMBLE_CUES, 100.)}
    store.insert_take_voice_contribution({"take_id": "past", "user_id": "u",
                                         "contribution": {"seconds": 80., "samples": [*safe, outlier]}})
    query = store.client.table.return_value.select.return_value.eq.return_value.neq.return_value
    result = query.order.return_value.order.return_value.range.return_value.execute.return_value
    result.data = [{"sample": outlier, "take_id": "past", "ord": 6}]
    assert tremble_reference(store, "u", "today")["target"]["pitch_mean_st"] == 4.
    assert store.baselines["u"]["cues"]["pitch_mean_st"]["n"] == 6
    result.data = []
    monkeypatch.setattr(ai_page, "skipped_ids", lambda *_: {"overlap"})
    assert tremble_reference(store, "u", "past")["target"]["pitch_mean_st"] == 4.
    monkeypatch.setattr(ai_page, "skipped_ids", lambda *_: {"overlap", "0"})
    assert tremble_reference(store, "u", "past") is None


def test_a_steady_pick_is_the_target_and_neither_uses_the_reference(monkeypatch):
    clips = [
        {"id": "tremble", "start_ms": 0, "end_ms": 1000, "cues": {}},
        {"id": "overlap", "start_ms": 500, "end_ms": 1500, "cues": {}},
        {"id": "steady-1", "start_ms": 2000, "end_ms": 3000, "cues": {"pitch_mean_st": 4}},
        {"id": "steady-2", "start_ms": 4000, "end_ms": 5000, "cues": {"pitch_mean_st": 6}},
        {"id": "middle", "start_ms": 6000, "end_ms": 7000, "cues": {}},
    ]
    offer = steady_offers(
        {"tremble": 0.9, "overlap": 0.05, "steady-1": 0.01, "steady-2": 0.02, "middle": 0.4},
        {"tremble": {"pattern": "tremble"}}, clips, rng=random.Random(1),
    )
    assert set(offer["shown_order"]) == {"steady-1", "steady-2"}
    steadier = next(item for item in offer["candidates"] if item["snippet_id"] == "steady-1")
    assert offer["steadier"] == steadier["label"]

    store = _Voice()
    store.baselines["speaker"] = {
        "speech_seconds": 80,
        "cues": {key: {"n": 5, "mean": 10.0, "m2": 5.0, "sd": 1.0} for key in TREMBLE_CUES},
    }
    picked = {
        "take_id": "picked", "user_id": "speaker", "steadier": "a",
        "candidates": [
            {"label": "a", "snippet_id": "steady-1", "cues": {key: 4.0 for key in TREMBLE_CUES}},
            {"label": "b", "snippet_id": "steady-2", "cues": {key: 6.0 for key in TREMBLE_CUES}},
        ],
    }
    store.picks["picked"] = dict(picked)
    assert tremble_reference(store, "speaker", "unreviewed")["source"] == "baseline"
    assert answer_steady(store, "picked", "a", "reviewer") is True
    assert answer_steady(store, "picked", "b", "reviewer") is False
    chosen = tremble_reference(store, "speaker", "picked")
    assert chosen["source"] == "steady"
    assert chosen["target"]["pitch_mean_st"] == 4.0
    assert chosen["spread"]["pitch_mean_st"] == 1.0

    from services import ai_page, speaker_normal
    with monkeypatch.context() as patch:
        patch.setattr(speaker_normal, "_client", lambda db: object())
        patch.setattr(ai_page, "skipped_ids", lambda db, take: {"steady-1"})
        patch.setattr(speaker_normal, "automatic_steady", lambda: True)
        patch.setattr(speaker_normal, "agreement_holds", lambda db: True)
        assert tremble_reference(store, "speaker", "picked")["source"] == "baseline"
        assert len(store.picks["picked"]["candidates"]) == 2

    store.picks["open"] = {
        "take_id": "open", "user_id": "speaker", "steadier": "a",
        "candidates": picked["candidates"],
    }
    assert answer_steady(store, "open", "neither", "reviewer") is True
    neither = tremble_reference(store, "speaker", "open")
    assert neither["source"] == "baseline"
    assert neither["target"]["pitch_mean_st"] == 10.0


def _spoken(take):
    words = [
        {"word": "speech", "start": 0.0, "end": 30.0},
        {"word": "again", "start": 40.0, "end": 70.0},
    ]
    clips = [
        {"id": f"{take}-a", "start_offset_ms": 0, "duration_ms": 30000,
         "transcript": "speech", "metrics": {"vv": _suite(120)}},
        {"id": f"{take}-b", "start_offset_ms": 40000, "duration_ms": 30000,
         "transcript": "again", "metrics": {"vv": _suite(140)}},
    ]
    return SimpleNamespace(
        session_id=take, user_id="speaker", recording_kind="spoken",
        paired_session_id=None, words_all=words, persisted_snippets=clips,
        signal=None, transcription_language="en",
    )


def _kept(store, take):
    return (
        take in store.contributions,
        any(str(row["take_id"]) == take for row in store.spots),
        take in store.picks,
    )


def test_an_imported_recording_adds_nothing():
    store = _Voice()
    store.sessions["own"] = {"source": "audit_upload", "created_at": "2026-12-01T00:00:00+00:00"}
    capture(_spoken("own"), database=store)
    assert _kept(store, "own") == (True, True, True)

    store.sessions["imported"] = {
        "source": "training_import", "created_at": "2026-12-01T00:00:00+00:00",
    }
    capture(_spoken("imported"), database=store)
    assert _kept(store, "imported") == (False, False, False)

    retry = _spoken("retry")
    retry.paired_session_id = "own"
    store.sessions["retry"] = {"source": "audit_upload", "created_at": "2026-12-02T00:00:00+00:00"}
    capture(retry, database=store)
    assert _kept(store, "retry") == (False, False, False)


def test_an_unread_session_adds_nothing():
    store = _Voice()
    store.sessions["own"] = {"source": "audit_upload", "created_at": "2026-12-01T00:00:00+00:00"}
    capture(_spoken("own"), database=store)
    assert _kept(store, "own") == (True, True, True)

    capture(_spoken("missing"), database=store)
    assert _kept(store, "missing") == (False, False, False)

    def _raise(_take_id):
        raise RuntimeError("session was not read")

    store.v2_get_session_by_id = _raise
    capture(_spoken("broken"), database=store)
    assert _kept(store, "broken") == (False, False, False)


def test_no_measure_reaches_a_speaker():
    store = _Voice()
    store.baselines["speaker"] = {
        "speech_seconds": 80,
        "cues": {key: {"n": 5, "mean": 17.5, "m2": 5.0, "sd": 1.0} for key in TREMBLE_CUES},
    }
    payload = screen(store, "speaker")
    assert set(payload) == {"ready", "progress", "recording_locked"}
    assert payload["recording_locked"] is False
    heard = usual(store, "speaker", "pitch", take_id="take")
    assert heard["middle"] == 17.5
    rendered = str(payload)
    assert "17.5" not in rendered
    assert "middle" not in rendered
    assert "jitter" not in rendered

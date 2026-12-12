"""
STORY    As a speaker, a tremble gets one private suggestion of why, read
         against my own usual, so the next step can be specific.
OUTCOME
  O1  A short gap and a long stretch since the last pause suggest
      breath/pause, and the measures that say so are kept.
  O2  Fillers or a mid-sentence pause above their usual suggest searching.
      Leaving the previous Ideal Text adds weight. A first Take with no
      plan still gets searching, kind first_take.
  O3  The same gap is short for one speaker and ordinary for another.
  O4  When nothing passes, there is no suggestion. Fewer than five samples
      pulls nothing.
  O5  The steady reference keeps measures and no cause. A second keep does
      not write another row.
  O6  A cause, a kind and a measure never reach a speaker.
  O7  Hard word needs unusually slow syllables and a separate word clue.
      An uploaded recording uses only that recording as its reference.
PROVES   O1 -> test_a_short_gap_and_a_long_stretch_suggest_breath_and_pause
         O2 -> test_fillers_a_mid_sentence_pause_and_leaving_the_plan_suggest_searching,
               test_a_first_take_with_fillers_above_usual_suggests_searching
         O3 -> test_the_same_gap_is_read_against_each_speakers_usual
         O4 -> test_nothing_passes_means_no_suggestion,
               test_fewer_than_five_samples_pull_nothing
         O5 -> test_the_steady_reference_keeps_measures_and_no_cause
         O6 -> test_a_cause_never_reaches_a_speaker
         O7 -> test_hard_word_needs_timing_and_a_clue,
               test_import_uses_its_own_speech_and_persists_the_winning_word
WHY      N781. The cause stays internal. The founder sets the cutoffs from
         blind labels. Whisper still drops Polish fillers; that is not fixed
         here.
"""
from __future__ import annotations

import json

import pytest

from services import cause_picker_vv as cause
from services.cause_picker_vv import (
    RULES_VERSION, guard, keep, measure, read_normal, strayed_from_plan, suggest,
)
from services.refusal import Refusal
from services.voice_album_practice_queue import build_practice_queue

_PLAN = "We doubled the team last year."
_USUAL = {"rank": 0.5, "n": 8, "middle": 1.0, "spread": 0.2}


def _words(start: float, count: int, text: str = "word") -> list[dict]:
    rows = []
    for index in range(count):
        at = start + index * 0.4
        rows.append({"word": text, "start": at, "end": at + 0.25})
    return rows


def _breath_audio():
    words = [{"word": "Done.", "start": 1.0, "end": 1.4}, *_words(1.7, 40)]
    pauses = [(1.45, 1.60)]
    window = {"start": 20.0, "end": 22.0}
    return window, words, pauses


def _search_audio():
    words = [
        {"word": "we", "start": 7.2, "end": 7.5},
        {"word": "um", "start": 8.8, "end": 9.1},
        {"word": "thought", "start": 9.2, "end": 9.6},
        {"word": "a", "start": 9.6, "end": 9.7},
        {"word": "different", "start": 9.7, "end": 9.95},
    ]
    pauses = [(7.55, 8.7)]
    window = {"start": 10.0, "end": 12.0}
    return window, words, pauses


def _normal(**ranks: float) -> dict:
    return {name: {"rank": rank, "n": 8, "middle": 1.0, "spread": 0.2} for name, rank in ranks.items()}


def test_a_short_gap_and_a_long_stretch_suggest_breath_and_pause():
    window, words, pauses = _breath_audio()
    measured = measure(window, words, pauses)
    assert measured["gap"]["seconds"] == pytest.approx(0.15, abs=0.02)
    assert measured["gap"]["kind"] == "sentence_end"
    assert measured["stretch"]["seconds"] > 15
    assert measured["stretch"]["words"] >= 30
    assert measured["breath_kind"] == "none_before_phrase"
    decision = suggest(window, measured, _normal(sentence_gap=0.05, stretch_seconds=0.92, speed=0.7), 3, _PLAN)
    assert decision["suggestion"] == "breath_and_pause"
    assert decision["kind"] == "none_before_phrase"
    assert "gap" in decision["pulled"] and "stretch_seconds" in decision["pulled"]
    assert "speed" in decision["pulled"]
    assert decision["also_heard"] == []
    assert decision["opening"] == "no"
    assert decision["rules_version"] == RULES_VERSION
    assert decision["suggestion_shown"] is False


def test_fillers_a_mid_sentence_pause_and_leaving_the_plan_suggest_searching():
    window, words, pauses = _search_audio()
    measured = measure(window, words, pauses)
    assert measured["search"]["fillers_per_100"] > 0
    assert measured["search"]["hesitation_s"] > 0.5
    assert strayed_from_plan(measured["search"]["words"], _PLAN) is True
    decision = suggest(
        window, measured,
        _normal(filler_rate=0.9, mid_sentence_gap=0.84, sentence_gap=0.5),
        3, _PLAN,
    )
    assert decision["suggestion"] == "searching"
    assert decision["kind"] == "repeated"
    assert set(decision["pulled"]) == {"fillers", "hesitation", "strayed"}
    assert decision["strayed"] is True
    assert decision["suggestion"] != "hard_word"
    assert measured["hard_word"]["text"]["rare"] is None


def test_a_first_take_with_fillers_above_usual_suggests_searching():
    window, words, pauses = _search_audio()
    measured = measure(window, words, pauses)
    assert strayed_from_plan(measured["search"]["words"], "") is None
    decision = suggest(window, measured, _normal(filler_rate=0.8), 1, "")
    assert decision["suggestion"] == "searching"
    assert decision["kind"] == "first_take"
    assert decision["strayed"] is None
    assert "fillers" in decision["pulled"]
    assert "strayed" not in decision["pulled"]


def test_the_same_gap_is_read_against_each_speakers_usual(monkeypatch):
    window, words, pauses = _breath_audio()
    measured = measure(window, words, pauses)

    def percentile(_database, user, name, _value, *, take_id, leave_out=None):
        if name == "sentence_gap":
            return 0.04 if user == "short" else 0.55
        return 0.5

    monkeypatch.setattr("services.vv_baseline.percentile", percentile)
    monkeypatch.setattr("services.vv_baseline.usual", lambda *_args, **_kwargs: dict(_USUAL))
    short = read_normal(object(), "short", "take", measured)
    ordinary = read_normal(object(), "ordinary", "take", measured)
    assert short["sentence_gap"]["rank"] == pytest.approx(0.04)
    assert ordinary["sentence_gap"]["rank"] == pytest.approx(0.55)
    assert suggest(window, measured, short, 2, _PLAN)["suggestion"] == "breath_and_pause"
    assert suggest(window, measured, ordinary, 2, _PLAN)["suggestion"] is None


def test_nothing_passes_means_no_suggestion():
    window, words, pauses = _breath_audio()
    measured = measure(window, words, pauses)
    decision = suggest(window, measured, _normal(sentence_gap=0.5, stretch_seconds=0.4, stretch_words=0.4), 2, _PLAN)
    assert decision["suggestion"] is None
    assert decision["also_heard"] == []
    assert decision["kind"] is None
    assert decision["pulled"] == []


def test_fewer_than_five_samples_pull_nothing(monkeypatch):
    window, words, pauses = _search_audio()
    measured = measure(window, words, pauses)
    monkeypatch.setattr("services.vv_baseline.usual", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("services.vv_baseline.percentile", lambda *_args, **_kwargs: None)
    assert read_normal(object(), "speaker", "take", measured) == {}
    decision = suggest(window, measured, {}, 4, "a completely different plan")
    assert decision["suggestion"] is None
    assert decision["strayed"] is True


class _Picks:
    def __init__(self):
        self.rows: list[dict] = []
        self.pick = {
            "answer": None, "steadier": "a",
            "candidates": [
                {"label": "a", "snippet_id": "steady-1", "start_ms": 15000, "end_ms": 18000},
                {"label": "b", "snippet_id": "steady-2", "start_ms": 21000, "end_ms": 23000},
            ],
        }

    def get_take_steady_pick(self, _take_id):
        return self.pick

    def list_ai_page_cause_picks(self, take_id):
        return [row for row in self.rows if row["take_id"] == take_id]

    def insert_ai_page_cause_pick(self, row):
        key = (row["take_id"], row["moment_id"], row["spot"], row["rules_version"])
        if any((item["take_id"], item["moment_id"], item["spot"], item["rules_version"]) == key
               for item in self.rows):
            return False
        self.rows.append(row)
        return True


def test_hard_word_needs_timing_and_a_clue():
    window = {"start": 2, "end": 6}
    words = [{"word": "international", "start": 2, "end": 3.8},
             {"word": "trade", "start": 3.9, "end": 4.1}]
    spot = {"syllable_times": [{"time": 1.89, "seconds": .01}, {"time": 2, "seconds": .36}]}
    measured = measure(window, words, spot=spot)
    assert measured["hard_word"]["word"] == "international"
    assert measured["hard_word"]["syllable_seconds"] == .36
    slot = {"rank": .96, "n": 8, "middle": .18, "spread": .06}
    normal = {"syllable_time": slot}
    pick = suggest(window, measured, normal, 2, "")
    assert pick["suggestion"] == "hard_word"
    assert pick["kind"] is None and pick["pulled"] == ["syllable_time", "long"]
    for changed in ({"n": 4}, {"rank": .89}, {"middle": .34}, {"spread": None}):
        assert suggest(window, measured, {"syllable_time": {**slot, **changed}}, 2, "")["suggestion"] is None
    assert suggest(window, measure(window, words[1:]), normal, 2, "")["suggestion"] is None
    assert suggest(window, measured, {}, 2, "")["suggestion"] is None
    stronger = suggest(window, measured, {**normal, **_normal(stretch_seconds=1)}, 2, "")
    assert stronger["suggestion"] == "breath_and_pause" and stronger["also_heard"] == ["hard_word"]


def test_import_uses_its_own_speech_and_persists_the_winning_word(monkeypatch):
    store = _Picks()
    store.pick = None
    monkeypatch.setattr(cause, "read_normal", lambda *_a, **_kw: pytest.fail("uploader baseline"))
    take = {"id": "import", "user_id": "uploader", "source": "training_import"}
    words = [{"word": "go", "start": i * .3, "end": i * .3 + .15} for i in range(7)]
    words.append({"word": "international", "start": 3, "end": 5})
    moments = [{"id": "m", "start_ms": 3000, "end_ms": 5000}]
    keep(store, take, moments, words)
    assert store.rows[0]["suggestion"] is None and store.rows[0]["kind"] is None
    assert store.rows[0]["measures"]["hard_word"]["selected"] is True
    assert cause.prediction(store, "import", "m") == "hard_word"
    assert cause.for_training(store, "import")[0]["suggestion"] == "hard_word"
    with pytest.raises(Refusal):
        guard({"nested": [store.rows[0]["measures"]]})


def test_current_abstention_beats_old_answer_in_either_order():
    store = _Picks()
    base = {"take_id": "t", "moment_id": "m", "spot": "tremble"}
    store.rows.append({**base, "rules_version": cause.PREVIOUS_VERSION, "suggestion": "searching"})
    assert cause.prediction(store, "t", "m") == "searching"
    store.rows.append({**base, "rules_version": RULES_VERSION, "suggestion": None})
    assert cause.prediction(store, "t", "m") is None
    store.rows.reverse()
    assert cause.prediction(store, "t", "m") is None


def test_capture_passes_private_pick_to_the_intervention_only(monkeypatch):
    from types import SimpleNamespace
    from services import intervention_picker_vv as ladder

    store = _Picks()
    store.rows.append({"take_id": "t", "moment_id": "m", "spot": "tremble", "rules_version": RULES_VERSION,
                       "suggestion": None, "measures": {"hard_word": {"selected": True}}})
    received = []
    monkeypatch.setattr(ladder, "settle", lambda _db, **kw: received.extend(kw["trembles"]))
    clips = [{"id": "m", "start_offset_ms": 300, "duration_ms": 1200}]
    ladder.keep_capture(store, SimpleNamespace(session_id="t", user_id="u"), [], clips, {"m"}, "en")
    assert received[0]["suggestion"] == "hard_word"
    assert "suggestion" not in clips[0]


def test_the_steady_reference_keeps_measures_and_no_cause(monkeypatch):
    window, words, pauses = _breath_audio()
    store = _Picks()
    monkeypatch.setattr(cause, "read_normal", lambda *_args, **_kwargs: _normal(
        sentence_gap=0.05, stretch_seconds=0.91))
    take = {"id": "take-1", "user_id": "speaker", "recording_id": "rec", "take_index": 2}
    moments = [{"id": "tremble-1", "start": window["start"], "end": window["end"]}]
    keep(store, take, moments, words, pauses, previous_ideal_text=_PLAN)
    keep(store, take, moments, words, pauses, previous_ideal_text=_PLAN)
    assert len(store.rows) == 2
    tremble = next(row for row in store.rows if row["spot"] == "tremble")
    steady = next(row for row in store.rows if row["spot"] == "steady")
    assert tremble["suggestion"] == "breath_and_pause"
    assert tremble["suggestion_shown"] is False
    assert steady["suggestion"] is None
    assert steady["kind"] is None
    assert steady["opening"] is None
    assert steady["measures"]["stretch"]["words"] > 0
    assert "cause" not in steady


class _Queue:
    def __init__(self, snippets):
        self.snippets = snippets

    def get_moment_suggestions_by_arc(self, _arc):
        return {snippet["id"]: {"kind": "emphasize"} for snippet in self.snippets}

    def list_confident_voice_self_reports(self, _arc):
        return []

    def list_owner_voice_album_routes(self, _arc):
        return []

    def get_snippets_by_session(self, _sid):
        return self.snippets


def test_a_cause_never_reaches_a_speaker():
    window, words, pauses = _breath_audio()
    measured = measure(window, words, pauses)
    decision = suggest(window, measured, _normal(sentence_gap=0.05, stretch_seconds=0.95), 2, _PLAN)
    assert decision["suggestion"] == "breath_and_pause"
    with pytest.raises(Refusal):
        guard({"suggestion": decision["suggestion"], "also_heard": [], "rules_version": RULES_VERSION})
    snippet = {
        "id": "clip-1", "metrics": {"cause_pick": decision, "measures": measured},
        "start_offset_ms": 0, "duration_ms": 1000,
    }
    queue = build_practice_queue(
        sessions_by_arc={"arc-1": [{"id": "take-1", "take_index": 1}]}, database=_Queue([snippet]))
    guard(queue)
    flat = json.dumps(queue)
    for banned in ("also_heard", "breath_and_pause", "suggestion_shown", RULES_VERSION,
                   "long_silence_after_fluent_speech", "cause_pick"):
        assert banned not in flat
    early = suggest({"start": 2.0, "end": 3.0}, measured, {}, 1, "")
    assert early["opening"] == "yes"

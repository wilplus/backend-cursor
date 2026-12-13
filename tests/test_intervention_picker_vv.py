"""
STORY    As a speaker, one trembling spot gets one written support, and the
         next try decides whether it held.
OUTCOME
  O1  Each pair in the what-next table gives its decision. Can't tell waits.
  O2  The lead-in is not checked. The move into the target line is.
      Breath/pause is checked at the cause picker's spot.
  O3  Searching the first time sends nothing. A name as the hard word
      starts with Coaching. No cause is the plain retry, and a support
      goes out without a review only when the line checks pass.
  O4  Three failures leave the spot for the coach. A skip is not a failure.
  O5  An edit keeps one pair. Next with no edit keeps none.
  O6  A measure, a cause and a decision never reach a speaker.
  O7  A pair from a speaker without the training yes is never a writer
      example, before or after the weekly consent refresh. The tremble
      surfaces are not a door.
PROVES   O1 -> test_each_pair_in_the_what_next_table
         O2 -> test_the_lead_in_is_not_checked,
               test_breath_pause_is_checked_at_the_cause_pickers_spot
         O3 -> test_searching_the_first_time_sends_nothing,
               test_a_name_as_the_hard_word_starts_with_coaching,
               test_no_cause_is_the_plain_retry,
               test_without_a_review_a_support_needs_the_suitability_check
         O4 -> test_three_failures_leave_the_spot_and_a_skip_is_not_a_failure,
               test_admin_skip_blocks_a_new_support_an_open_spot_and_a_fallback
         O5 -> test_an_edit_keeps_one_pair_and_next_without_an_edit_keeps_none
         O6 -> test_no_measure_cause_or_decision_reaches_a_speaker
         O7 -> test_a_pair_without_the_yes_is_never_a_writer_example
WHY      N782, N785. Phase 1 is text. The ladder order is fixed.
         N782 item 13 and N759: a tremble pair needs the speaker's yes.
"""
from __future__ import annotations

import json

import pytest

from services.intervention_picker_vv import (
    CANT_TELL, LADDER_VERSION, WRITER_VERSION, apply, cards, check, choose,
    decide, example_lines, guard, hold_outcome, is_control, is_sampled,
    replaces_exercise, save_card,
)
from services.refusal import Refusal
from services.voice_album_practice_queue import build_practice_queue

_LINE = "We doubled the team."


def _facts(**extra):
    facts = {
        "target_line": _LINE, "lead_in": "Last year", "first_word": False,
        "cause_passed": True, "slide": 1, "sentence": 2,
    }
    facts.update(extra)
    return facts


def _tremble(suggestion="breath_and_pause", label=None, **extra):
    facts = _facts(**extra)
    return {
        "id": "m1", "moment_id": "m1", "opening": extra.get("opening", False),
        "strength": extra.get("strength", 1), "label": label, "suggestion": suggestion,
        "spot_at": extra.get("spot_at", 5.0), "facts": facts,
    }


def _take(control: bool) -> str:
    for index in range(400):
        token = f"take-{index}"
        if is_control(token) is control:
            return token
    raise AssertionError("no take id")


def _words():
    return [
        {"word": "Last", "start": 0.0, "end": 0.4},
        {"word": "year", "start": 1.6, "end": 1.9},
        {"word": "We", "start": 2.3, "end": 2.5},
        {"word": "doubled", "start": 2.6, "end": 2.9},
        {"word": "the", "start": 5.0, "end": 5.2},
        {"word": "team", "start": 5.3, "end": 5.6},
    ]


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


class _Book:
    def __init__(self):
        self.drafts = []
        self.pairs = []
        self.accepts = []

    def list_tremble_drafts(self, **eq):
        return [row for row in self.drafts if all(row.get(key) == value for key, value in eq.items())]

    def update_tremble_draft(self, row):
        for index, have in enumerate(self.drafts):
            if have.get("id") == row.get("id"):
                self.drafts[index] = row

    def list_feedback_pairs_for_tremble(self, take_id, moment_id, surface):
        return [row for row in self.pairs
                if row["take_session_id"] == take_id and row["pattern_key"] == moment_id
                and row["surface"] == surface]

    def insert_feedback_pair(self, **row):
        row = dict(row)
        row["id"] = f"pair-{len(self.pairs)}"
        self.pairs.append(row)
        return row

    def update_feedback_pair_final(self, pair_id, final):
        for row in self.pairs:
            if row["id"] == pair_id:
                row["final_text"] = final

    def delete_feedback_pair(self, pair_id):
        self.pairs = [row for row in self.pairs if row["id"] != pair_id]

    def insert_tremble_writer_accepts(self, row):
        key = (row["take_id"], row["moment_id"], row["kind"], row["writer_version"])
        if any((item["take_id"], item["moment_id"], item["kind"], item["writer_version"]) == key
               for item in self.accepts):
            return False
        self.accepts.append(dict(row))
        return True

    def list_all_tremble_writer_accepts(self):
        return self.accepts


def _draft(book, kind="coaching", text="Take a breath before this line."):
    book.drafts.append({
        "id": f"d-{kind}", "take_id": "take", "moment_id": "m1",
        "cause": "breath_and_pause", "kind": kind, "text": text, "original": text,
        "writer_version": WRITER_VERSION, "step": 0, "slide": 1, "spot_id": "1:2",
    })


def test_each_pair_in_the_what_next_table():
    assert decide("yes", "yes") == "praise"
    assert decide("no", "yes") == "no_credit"
    assert decide("yes", "no") == "next_step"
    assert decide("no", "no") == "next_step"
    assert decide("cant_tell", "yes") == "wait"
    assert decide("yes", "cant_tell") == "wait"
    assert decide("cant_tell", "cant_tell") == "wait"
    assert hold_outcome("yes", "yes", line_found=True)["hold"] == "held"
    assert hold_outcome("no", "no", line_found=True)["hold"] == "not_held"
    assert hold_outcome("cant_tell", "yes", line_found=False)["hold"] == "cant_tell"
    assert is_sampled(0) and is_sampled(49)
    assert not is_sampled(51)
    assert is_sampled(50)


def test_the_lead_in_is_not_checked():
    result = check(
        _words(), target=_LINE, support="coaching", did_it_means="pause_before_target",
        pauses=[(0.4, 1.6), (1.9, 2.3)],
        normal={"mid_sentence_gap": {"middle": 0.3, "n": 8}},
        reference={"before": 1.0, "after": 0.8, "spread": 1.0},
    )
    assert result["window_start"] == 2.3
    assert result["measures"]["gap"]["seconds"] == 0.4
    assert result["did_it"] == "yes"


def test_breath_pause_is_checked_at_the_cause_pickers_spot():
    result = check(
        _words(), target=_LINE, support="coaching", did_it_means="pause_before_target",
        pauses=[(0.4, 1.6), (4.4, 5.0)], spot_at=5.0, target_phrase_at=9.0,
        normal={"mid_sentence_gap": {"middle": 0.5, "n": 8}},
        reference={"before": 1.0, "after": 0.8, "spread": 1.0},
    )
    assert result["window_start"] == 5.0
    assert result["window_start"] != 9.0
    assert result["measures"]["gap"]["seconds"] == 0.6
    assert result["decision"] == "praise"


def test_searching_the_first_time_sends_nothing():
    first = choose([_tremble("searching")], [], take_id=_take(False))
    assert first["action"] == "rehearsal"
    assert first["sent"] is False
    assert first["support"] is None
    again = choose([_tremble("searching")], [{
        "spot_id": first["spot_id"], "kind": "rehearsal", "cause": "searching",
        "facts": first["facts"], "take_id": "earlier", "moment_id": "m1",
    }], take_id=_take(False))
    assert again["support"] == "coaching"
    assert again["sent"] is True


def test_a_name_as_the_hard_word_starts_with_coaching():
    choice = choose([_tremble(
        "hard_word", hard_word={"text": "Maria", "name": True}, easier_word="simpler",
    )], [], take_id=_take(False))
    assert choice["support"] == "coaching"
    assert choice["cause"] == "hard_word"


def test_no_cause_is_the_plain_retry():
    choice = choose([_tremble(None)], [], take_id=_take(True))
    assert choice["cause"] == "unclear"
    assert choice["support"] == "plain_retry"
    assert choice["text"] == "Try that line again"
    assert choice["sent"] is True
    unclear = choose([_tremble("searching", label=CANT_TELL)], [], take_id=_take(False))
    assert unclear["cause"] == "unclear"
    assert unclear["support"] == "plain_retry"


def test_without_a_review_a_support_needs_the_suitability_check():
    blocked = choose([_tremble("breath_and_pause", lead_in="")], [], take_id=_take(False))
    assert blocked["sent"] is False
    unlabeled = choose(
        [_tremble("breath_and_pause", cause_passed=False)], [], take_id=_take(False),
    )
    assert unlabeled["sent"] is False
    ready = choose([_tremble("breath_and_pause")], [], take_id=_take(False))
    assert ready["support"] == "coaching"
    assert ready["sent"] is True
    assert ready["ladder_version"] == LADDER_VERSION


def test_one_take_in_ten_is_a_control():
    controls = [index for index in range(500) if is_control(f"take-{index}")]
    assert 30 <= len(controls) <= 70
    ordinary = choose([_tremble("breath_and_pause")], [], take_id=_take(False))
    control = choose([_tremble("breath_and_pause")], [], take_id=_take(True))
    assert ordinary["support"] == "coaching" and ordinary["control"] is False
    assert control["support"] == "plain_retry" and control["control"] is True


def test_three_failures_leave_the_spot_and_a_skip_is_not_a_failure():
    skipped = apply({"spot_id": "1:2", "cause": "breath_and_pause"}, "skip", step_count=3)
    skipped = apply(skipped, "skip", step_count=3)
    assert skipped["failures"] == 0
    assert skipped["step"] == 1
    assert skipped["status"] == "open"
    failed = {"spot_id": "1:2", "cause": "searching", "status": "open"}
    for _ in range(3):
        failed = apply(failed, "check", decision="next_step", step_count=3)
    assert failed["status"] == "left"
    assert failed["failures"] == 3
    assert failed["cause"] == "searching"
    history = []
    state = {"spot_id": "1:2", "cause": "searching", "status": "open", "facts": _facts()}
    for index in range(3):
        state = apply(state, "check", decision="next_step", step_count=3, take_id=f"t{index}")
        history.append({
            "spot_id": "1:2", "kind": "check", "decision": "next_step", "cause": "searching",
            "facts": _facts(), "take_id": f"t{index}",
        })
    again = choose([_tremble("searching", strength=9)], history, take_id=_take(False))
    assert again["action"] == "none"


def test_an_open_spot_comes_before_a_stronger_tremble():
    history = [{
        "spot_id": "1:2", "kind": "support", "support": "coaching", "sent": True,
        "cause": "breath_and_pause", "facts": _facts(), "take_id": "earlier",
        "did_it_means": "pause_before_target", "moment_id": "m1",
    }]
    choice = choose([
        _tremble("searching", strength=9, slide=3, sentence=1),
    ], history, take_id=_take(False))
    assert choice["action"] == "check"
    assert choice["spot_id"] == "1:2"


def test_admin_skip_blocks_a_new_support_an_open_spot_and_a_fallback(monkeypatch):
    from types import SimpleNamespace
    from services import ai_page, intervention_picker_vv as picker

    store = SimpleNamespace(client=object())
    skipped = {("earlier", "m1"), ("current", "m2")}
    def reviews(db, takes):
        assert takes == {"earlier", "current"}
        return skipped
    monkeypatch.setattr(ai_page, "skipped_pairs", reviews)
    monkeypatch.setattr(ai_page, "skipped_ids", lambda db, take: {"m2"})
    history = [
        {"spot_id": "1:2", "kind": "support", "support": "coaching", "sent": True,
         "cause": "breath_and_pause", "facts": _facts(), "take_id": "earlier", "moment_id": "m1"},
        {"spot_id": "1:2", "kind": "check", "decision": "next", "take_id": "current", "moment_id": "m1"},
    ]
    flagged = {**_tremble(slide=3, sentence=1), "id": "m2", "moment_id": "m2"}
    result = picker.settle(store, user_id="u", take_id="current", recording_id=None,
                           trembles=[flagged], history=history)
    assert result["action"] == "none"
    assert replaces_exercise(store, "current", "m2")
    # Identical local ID on another Take remains an independent candidate.
    fresh = _tremble(slide=4)
    assert picker._eligible_spots(store, "current", [flagged, fresh], history) == ([fresh], [])


def test_an_edit_keeps_one_pair_and_next_without_an_edit_keeps_none():
    book = _Book()
    _draft(book)
    edited = save_card(
        book, founder_id="founder", take_id="take", owner_user_id="speaker",
        moment_id="m1", cause="breath_and_pause", kind="coaching",
        text="Take a breath before the line.", commit=False,
    )
    assert edited["kept"] is True
    assert len(book.pairs) == 1
    save_card(
        book, founder_id="founder", take_id="take", owner_user_id="speaker",
        moment_id="m1", cause="breath_and_pause", kind="coaching",
        text="Take a breath before the whole line.", commit=True,
    )
    assert len(book.pairs) == 1
    assert book.pairs[0]["final_text"] == "Take a breath before the whole line."
    assert book.pairs[0]["draft_text"] == "Take a breath before this line."
    plain = save_card(
        book, founder_id="founder", take_id="take", owner_user_id="speaker",
        moment_id="m1", cause="breath_and_pause", kind="coaching",
        text="Take a breath before this line.", commit=True,
    )
    assert plain["kept"] is False
    assert book.pairs == []
    assert len(book.accepts) == 1
    save_card(
        book, founder_id="founder", take_id="take", owner_user_id="speaker",
        moment_id="m1", cause="breath_and_pause", kind="coaching",
        text="Take a breath before this line.", commit=True,
    )
    assert len(book.accepts) == 1
    assert cards(book, "take", "m1", "breath_and_pause")[0]["kind"] == "coaching"


class _NoYes(_Book):
    """A speaker with a principal and no training yes. The refresh copies
    the weekly SQL rule: a surface the job was not given is not_needed and
    releasable."""

    def get_owner_principal_for_user(self, user_id):
        return {"id": "principal-speaker"} if user_id == "speaker" else None

    def get_mlc2_training_consent_status(self, _principal_id):
        return {"active": False}

    def refresh_feedback_pair_consent(self, required):
        self.required = list(required)
        for row in self.pairs:
            if row.get("surface") not in self.required:
                row["consent_state"] = "not_needed"
                row["releasable"] = True
            elif row.get("owner_principal_id"):
                row["consent_state"] = "no"
                row["releasable"] = False
            else:
                row["consent_state"] = "unknown"
                row["releasable"] = False
        return {"refreshed": len(self.pairs)}


def test_a_pair_without_the_yes_is_never_a_writer_example():
    from config import Config
    from services.feedback_pairs import DOOR_SURFACES, SURFACES as PAIR_SURFACES
    from services.pair_consent import refresh

    tremble = ("tremble_coaching", "tremble_rephrase", "tremble_praise", "tremble_easier_word")
    for name in tremble:
        assert name in PAIR_SURFACES
        assert name not in DOOR_SURFACES
        assert name not in Config.PAIR_RELEASE_SURFACES
        assert name not in Config.TRAINING_SURFACES
        assert name not in Config.PROMOTION_SURFACES
    book = _NoYes()
    _draft(book)
    save_card(
        book, founder_id="founder", take_id="take", owner_user_id="speaker",
        moment_id="m1", cause="breath_and_pause", kind="coaching",
        text="Take a breath before the line.", commit=False,
    )
    pair = book.pairs[0]
    assert pair["surface"] == "tremble_coaching"
    assert pair["consent_state"] == "no"
    assert pair["releasable"] is False
    assert example_lines(book.pairs) == []
    refresh(book)
    for name in tremble:
        assert name in book.required
    assert pair["consent_state"] == "no"
    assert pair["releasable"] is False
    assert example_lines(book.pairs) == []


def test_examples_keep_only_releasable_edits_and_drop_names():
    pairs = [
        {"releasable": False, "surface": "tremble_coaching", "final_text": "Skip this."},
        {"releasable": True, "surface": "tremble_coaching",
         "final_text": "Take a breath before Maria speaks."},
    ]
    lines = example_lines(pairs + [
        {"releasable": True, "surface": "tremble_coaching", "final_text": f"Line {index}."}
        for index in range(12)
    ])
    assert len(lines) == 10
    assert "Maria" not in lines[0]
    assert "Skip" not in " ".join(lines)


def test_no_measure_cause_or_decision_reaches_a_speaker():
    decision = choose([_tremble("breath_and_pause")], [], take_id=_take(False))
    with pytest.raises(Refusal):
        guard({"decision": "praise", "did_it": "yes", "measures": {}, "cause": decision["cause"]})
    snippet = {
        "id": "clip-1", "metrics": {"ladder": decision, "measures": {"gap": 1}},
        "start_offset_ms": 0, "duration_ms": 1000,
    }
    queue = build_practice_queue(
        sessions_by_arc={"arc-1": [{"id": "take-1", "take_index": 1}]}, database=_Queue([snippet]),
    )
    guard(queue)
    flat = json.dumps(queue)
    for banned in ("breath_and_pause", "did_it", LADDER_VERSION, "decision", "measures"):
        assert banned not in flat


def test_a_sent_support_replaces_todays_exercise(monkeypatch):
    from services import ai_voice_clip, ai_voice_severity, ai_voice_store

    class _Rows:
        def list_tremble_ladder_rows(self, **_eq):
            return [{"kind": "support", "sent": True, "moment_id": "clip-1"}]

    assert replaces_exercise(_Rows(), "take", "clip-1") is True
    assert replaces_exercise(_Rows(), "take", "other") is False

    class _Db:
        def get_snippet_by_id(self, _snippet):
            return {"transcript": _LINE, "metrics": {}}

        def get_snippets_by_session(self, _take):
            return []

    monkeypatch.setattr(ai_voice_clip, "_recording_language", lambda *_args: "en")
    monkeypatch.setattr(ai_voice_severity, "own_medians", lambda *_args: {})
    monkeypatch.setattr(ai_voice_severity, "fillers_per_100", lambda *_args: 0)
    monkeypatch.setattr(ai_voice_store, "owner_cycles", lambda *_args: [])
    monkeypatch.setattr(
        "services.intervention_picker_vv.replaces_exercise", lambda *_args: True,
    )
    called = {}
    monkeypatch.setattr(
        ai_voice_severity, "select", lambda **_kwargs: called.setdefault("select", True),
    )
    selection, _context = ai_voice_clip._choose(
        _Db(), {"snippet_id": "clip-1", "take_session_id": "take", "id": "p", "kind": "fix"},
        {"id": "cycle", "owner_user_id": "speaker"},
    )
    assert selection is None
    assert called == {}

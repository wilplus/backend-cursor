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
from copy import deepcopy

import numpy as np
import pytest

from services import ai_page, intervention_fragments as reviews, intervention_picker_vv as picker
from services import intervention_retries as retries, practice_vv as vv
from services.intervention_picker_vv import (
    CANT_TELL, LADDER_VERSION, WRITER_VERSION, apply, cards, check, choose,
    decide, example_lines, guard, hold_outcome, is_control, is_sampled,
    replaces_exercise, save_card,
)
from services.refusal import Refusal
from services.snippet_tables import SNIPPETS_TABLE
from services.voice_album_practice_queue import build_practice_queue
from tests.fakes import FakeQuery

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


# Private fragment review. Matching instructions can share wording, but every
# correction and retry stays bound to its own saved label and time range.
TAKE = "11111111-1111-4111-8111-111111111111"
SCOPE = ("founder", TAKE, "moment", "rules-1")
LINE = "now say this then we accelerate again say this today"
FIRST: dict = {"answer": "no", "prior_label": False, "version": "phrase-timing-v1",
         "reviewer": "founder", "ranges": [{"id": "p1", "start_ms": 21000, "end_ms": 22600}]}
REVIEW = {"initial": "no", "prior_label": False, "version": FIRST["version"], "assisted": True,
          "ranges": [{**FIRST["ranges"][0], "result": "adjusted", "fragment_id": "f1"}],
          "added": ["f2", "f3"], "complete": True}
FIRST_PART = dict(id="f1", start_ms=21000, end_ms=22500, cause="breath_and_pause", quote="say this",
                  kind="coaching", draft="Client text", comment="Pause before this line.", intervention_id="i1")
SECOND = dict(id="f2", start_ms=24000, end_ms=25500, cause="hard_word", quote="we accelerate",
              kind="rephrase", draft="we hurry", comment="we hurry", intervention_id="i2")
THIRD = dict(FIRST_PART, id="f3", start_ms=27000, end_ms=28500, draft="pause before this line.")
PARTS = [FIRST_PART, SECOND, THIRD]


def words(line=LINE, offset=0):
    return [{"word": token, "start": i + offset, "end": i + offset + .5}
            for i, token in enumerate(line.split())]


class Book:
    """The private tables on either side of the admin handoff, with insert-only events."""
    def __init__(self):
        self.client = self
        self.clock = 0
        self.moment = dict(take_id=TAKE, moment_id="moment", rules_version="rules-1",
                           start_ms=20000, end_ms=35000, first_review=FIRST)
        self.labels = []
        self.events = []
        self.other_reviews = []
        self.visible = True

    def v2_get_session_by_id(self, take_id):
        if take_id == TAKE and self.visible:
            return dict(id=TAKE, user_id="speaker", source="training_import", analysis_state="ready")

    def table(self, name):
        def read(query):
            data = {ai_page.MOMENTS: [self.moment], ai_page.TABLE: self.labels,
                    ai_page.REVIEWS: self.labels[:1] + self.other_reviews, "ai_page_excluded_moments": [],
                    picker._LADDER_TABLE: self.events,
                    SNIPPETS_TABLE: [dict(session_id=TAKE, words=words(offset=20))]}[name]
            if query.payload:
                assert name == picker._LADDER_TABLE
                if any(r["spot_id"] == query.payload["spot_id"] for r in data):
                    return []
                self.clock += 1
                row = dict(query.payload, created_at=self.clock)
                data.append(deepcopy(row))
                return [row]
            for op, args, _ in query.calls:
                if op == "eq":
                    data = [r for r in data if r.get(args[0]) == args[1]]
                if op == "like":
                    data = [r for r in data if r[args[0]].startswith(args[1].rstrip("%"))]
            return deepcopy(data)
        return FakeQuery(read)

    def confirm(self, part):
        current = {k: part[k] for k in ("id", "start_ms", "end_ms", "cause", "quote")}
        self.moment["cause_checkpoint"] = {
            "base": self.labels[0]["id"] if self.labels else None,
            "state": {"current": part["id"], "fragments": [current, {"id": "pending", "cause": ""}]},
        }
        return reviews.propose(self, *SCOPE, part["id"])

    def save(self, parts=PARTS, complete=True, **extra):
        self.clock += 1
        self.labels.insert(0, {
            "id": f"v{len(self.labels)+1}", "labeled_at": self.clock, "labeled_by": "founder",
            "take_id": TAKE, "moment_id": "moment", "rules_version": "rules-1",
            "start_ms": 20000, "end_ms": 35000, "trembling": "yes" if parts else "no",
            "cause": "searching", "blind": True, "fragments": deepcopy(parts),
            "fragment_review": dict(REVIEW, complete=complete), **extra,
        })


def test_confirm_before_edit_and_split_preserve_both_sources():
    db = Book()
    first, second, third = [db.confirm(p) for p in PARTS]
    assert first["proposal_id"] != third["proposal_id"] and first["text"] == third["text"]
    assert third == db.confirm(THIRD) and len(db.events) == 3
    assert second["kind"] == "coaching" and second["writer_version"]
    with pytest.raises(Refusal):
        reviews.propose(db, *SCOPE, "pending")
    with pytest.raises(Refusal):
        retries.pin_offer(db, *SCOPE)
    db.save(PARTS[::-1])
    with pytest.raises(Refusal):
        reviews.propose(db, *SCOPE, "f3")
    result = reviews.reviewed(db, *SCOPE)
    assert result["first_review"] == FIRST and result["fragment_review"] == REVIEW
    a, b, c = result["fragments"]
    assert a["draft"] == "Client text" and a["proposal"]["text"] != a["draft"]
    assert a["correction"] == {"draft": a["draft"], "final": a["comment"]} and b["kind_changed"]
    assert b["proposal"] == second and b["correction"] is None
    assert c["proposal"] == third
    assert c["correction"] == {"draft": "pause before this line.", "final": a["comment"]}
    db.save([FIRST_PART, SECOND, dict(THIRD, intervention_id="split", comment="Breathe before this line.")])
    db.save([dict(THIRD, comment="Unfinished")], complete=False)
    result = reviews.reviewed(db, *SCOPE)
    assert (result["label_id"], result["previous_label_id"]) == ("v2", "v1")
    last = result["fragments"][2]
    assert last["proposal"] == third and last["intervention_id"] == "split"
    assert last["previous"]["id"] == "f3"
    assert last["previous"]["intervention_id"] == "i1"
    db.save([dict(THIRD, end_ms=29000)])
    assert reviews.reviewed(db, *SCOPE)["fragments"][0]["proposal"] is None
    assert picker.replay(db.events) == {} and not picker.replaces_exercise(db, TAKE, "moment")


def test_pending_unknown_and_skipped_ranges_never_supply_support():
    db = Book()
    with pytest.raises(Refusal):
        reviews.propose(db, *SCOPE, "f1")
    assert db.confirm(dict(FIRST_PART, cause="can't tell")) is None
    assert db.confirm(dict(SECOND, cause="searching", quote="")) is None
    assert not db.events
    db.save([dict(x, kind="skip", comment="", intervention_id=None, cause=c)
             for x, c in zip(PARTS, ("can't tell", "hard_word", "searching"))])
    assert all(f["correction"] is None for f in reviews.reviewed(db, *SCOPE)["fragments"])
    with pytest.raises(Refusal):
        retries.pin_offer(db, *SCOPE)
    db.save()
    db.save([])
    with pytest.raises(Refusal):
        reviews.reviewed(db, *SCOPE)
    with pytest.raises(Refusal):
        reviews.reviewed(db, "another", *SCOPE[1:])
    with pytest.raises(Refusal):
        reviews.reviewed(db, *SCOPE[:-1], "rules-2")


def _tone(hz, seconds):
    return (.15 * np.sin(np.arange(int(16000*seconds))*2*np.pi*hz/16000)).astype("float32")


@pytest.fixture
def practice(monkeypatch):
    db = Book()
    db.save()
    target, reason = vv.cues(_tone(175, 2), 0, 1.5)
    assert not reason
    monkeypatch.setattr(ai_page, "_recording", lambda *_: {"storage_path": "test"})
    monkeypatch.setattr(vv.vv_suite, "_recording_pcm", lambda _: _tone(230, 36))
    monkeypatch.setattr(vv.vv_baseline, "usual", lambda *a, **k: {"middle": .25, "n": 10})
    monkeypatch.setattr(vv.vv_baseline, "tremble_reference",
                        lambda *_: {"target": target, "spread": dict.fromkeys(target, 1.)})
    return db


def _check(db, offer, retry, line, pcm):
    return retries.check_retry(db, *SCOPE[:2], offer["offer_id"], retry,
                               words=words(line), pcm=pcm, duration_ms=10000)


def test_split_and_regroup_keep_drafts_and_retries_with_their_fragments(practice):
    db = practice
    # These are complete saved versions. The admin assigns IDs on save, including on regroup.
    original = retries.pin_offer(db, *SCOPE)
    edited = dict(FIRST_PART, intervention_id="new", comment="Pause  before this line.")
    db.save([edited, SECOND, THIRD])
    split = retries.pin_offer(db, *SCOPE)
    db.save(PARTS)
    regrouped = retries.pin_offer(db, *SCOPE)
    assert [len(x["instructions"]) for x in (original, split, regrouped)] == [2, 3, 2]
    assert [x["label_id"] for x in (original, split, regrouped)] == ["v1", "v2", "v3"]
    first, _, third = reviews.reviewed(db, *SCOPE)["fragments"]
    assert first["previous"] == edited and third["previous"] == THIRD
    assert first["correction"]["draft"] == FIRST_PART["draft"]
    assert third["correction"]["draft"] == THIRD["draft"]
    pcm = _tone(175, 10)
    pcm[8000:16000] = 0
    for offer in (original, split, regrouped):
        checked = _check(db, offer, "try-" + offer["label_id"], LINE, pcm)
        assert checked["label_id"] == offer["label_id"]
        left, _, right = checked["fragments"]
        assert left["evidence"]["instruction"] == (edited if offer == split else FIRST_PART)["comment"]
        assert right["evidence"]["instruction"] == THIRD["comment"]
        assert left["credited"] and not right["credited"]
        assert [(t["fragment_id"], t["start_ms"], t["end_ms"]) for t in (left, right)] == [
            ("f1", 21000, 22500), ("f3", 27000, 28500)]


def test_one_saved_link_cannot_cover_different_decisions(practice):
    db = practice
    for change in ({"cause": "searching"}, {"kind": "rephrase"}, {"comment": THIRD["draft"]},
                   {"comment": "Pause  before this line."}, {"kind": "skip", "comment": ""}):
        db.save([FIRST_PART, dict(THIRD, **change)])
        with pytest.raises(Refusal):
            retries.pin_offer(db, *SCOPE, fragment_id="f1")
    assert not db.events


def test_whole_retry_checks_repeated_words_in_position_and_keeps_old_offer(practice):
    db = practice
    offer = retries.pin_offer(db, *SCOPE)
    assert offer["start_ms"] == 20000 and offer["end_ms"] == 35000
    assert [t["intervention_id"] for t in offer["fragments"]] == ["i1", "i2", "i1"]
    assert len(offer["instructions"]) == 2
    db.save([dict(THIRD, intervention_id="split", comment="Next review.")])
    pcm = _tone(175, 10)
    pcm[8000:16000] = 0
    pcm[7*16000:] = _tone(230, 3)
    result = _check(db, offer, "try-1", LINE, pcm)
    assert result["label_id"] == "v1"
    a, b, c = result["fragments"]
    assert [t["fragment_id"] for t in result["fragments"]] == ["f1", "f2", "f3"]
    assert a["credited"] and a["evidence"]["window"] == [1, 2.5]
    assert b["did_it"] == "no" and b["steadier"] == "yes" and not b["credited"]
    assert c["steadier"] == "no" and c["evidence"]["window"] == [7, 8.5]
    assert c["evidence"]["instruction"] == FIRST_PART["comment"] and not c["credited"]
    assert _check(db, offer, "try-1", "", None) == result
    assert len(db.events) == 2
    latest = retries.pin_offer(db, *SCOPE)
    assert latest["label_id"] == "v2" and list(latest["instructions"]) == ["split"]
    with pytest.raises(Refusal):
        _check(db, latest, "try-1", LINE, pcm)
    assert picker.replay(db.events) == {} and not any(e["sent"] for e in db.events)
    json.dumps(db.events, allow_nan=False)


def test_only_the_requested_fragment_and_no_ambiguous_credit(practice):
    db = practice
    full = retries.pin_offer(db, *SCOPE)
    missing = _check(db, full, "partial", "say this", _tone(175, 2))
    assert all(x["did_it"] == x["steadier"] == "cant_tell" for x in missing["fragments"])
    single = retries.pin_offer(db, *SCOPE, fragment_id="f2")
    result = _check(db, single, "one", "we hurry", _tone(175, 2))
    assert len(result["fragments"]) == 1
    assert result["fragments"][0]["credited"] and result["fragments"][0]["fragment_id"] == "f2"
    with pytest.raises(Refusal):
        retries.pin_offer(db, *SCOPE, fragment_id="missing")
    with pytest.raises(Refusal):
        retries.check_retry(db, "another", TAKE, single["offer_id"], "one", words=[], pcm=None, duration_ms=1)
    db.save([FIRST_PART, dict(THIRD, kind="skip", intervention_id=None, comment="")])
    unmarked = retries.pin_offer(db, *SCOPE)
    ambiguous = _check(db, unmarked, "unmarked", "say this", _tone(175, 2))
    assert ambiguous["fragments"][0]["steadier"] == "cant_tell"
    selected = retries.pin_offer(db, *SCOPE, fragment_id="f1")
    explicit = _check(db, selected, "explicit", "say this", _tone(175, 2))
    assert explicit["fragments"][0]["steadier"] == "yes"
    db.visible = False
    with pytest.raises(Refusal):
        _check(db, single, "one", "", None)


def test_only_founder_can_get_the_confirmed_proposal_from_the_server(monkeypatch):
    from flask import Flask
    import auth
    from routes import admin
    from routes.v2 import register_domains, intervention_picker
    from routes.v2.blueprint import v2_bp

    register_domains()
    app = Flask(__name__)
    app.register_blueprint(v2_bp, url_prefix="/v2")
    client = app.test_client()
    db = Book()
    monkeypatch.setattr(intervention_picker, "db", db)
    monkeypatch.setattr(auth, "verify_supabase_token", lambda token: {"sub": token, "email": token})
    monkeypatch.setattr(admin, "is_admin", lambda _: True)
    monkeypatch.setattr(admin, "is_founder_email", lambda email: email == "founder")
    path = f"/v2/admin/ai-page/{TAKE}/intervention-proposal"
    request = {"moment_id": "moment", "rules_version": "rules-1", "fragment_id": "f1"}

    def post(user="founder", **extra):
        return client.post(path, headers={"Authorization": "Bearer " + user}, json={**request, **extra})

    assert client.post(path, json=request).status_code == 401
    assert post("other").status_code == 403
    assert post(cause="searching", draft="unsaved").status_code == 400
    assert post().status_code == 409 and not db.events
    db.moment["cause_checkpoint"] = {"base": None, "state": {
        "current": "f1", "fragments": [dict(id="f1", start_ms=21000, end_ms=22500,
                                           cause="searching", quote="say this", comment="")]}}
    response = post()
    assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
    visible = response.get_json()["proposal"]
    assert visible["kind"] == "coaching" and "'say'" in visible["text"]
    assert {"cause", "reviewer", "first_review", "score", "baseline"}.isdisjoint(visible)
    assert post().get_json()["proposal"] == visible and len(db.events) == 1


def test_shared_pause_inside_each_fragment_uses_its_own_weekday(practice):
    db = practice
    line = "On Monday we practice then on Friday we practice"
    one = dict(FIRST_PART, start_ms=20000, end_ms=23500, quote="On Monday we practice",
               comment="Pause briefly after the day of the week. Then say the rest in one breath.")
    two = dict(one, id="f3", start_ms=25000, end_ms=28500, quote="on Friday we practice")
    db.save([one, two])
    original = words(line, 20)
    old_table = db.table
    db.table = lambda name: (FakeQuery([{"words": original}]) if name == SNIPPETS_TABLE else old_table(name))
    offer = retries.pin_offer(db, *SCOPE)
    pcm = _tone(175, 10)
    pcm[24000:32000] = 0  # after Monday
    pcm[72000:80000] = 0  # before "on Friday" is the wrong boundary
    first, last = _check(db, offer, "weekdays", line, pcm)["fragments"]
    assert first["did_it"] == "yes" and last["did_it"] == "no"
    assert first["evidence"]["action_at"] == 2 and last["evidence"]["action_at"] == 7
    assert last["evidence"]["window"] == [5, 8.5]
    db.save([dict(one, comment="Pause after a word that isn't here.")])
    uncertain = retries.pin_offer(db, *SCOPE)
    result = _check(db, uncertain, "ambiguous", line, pcm)["fragments"][0]
    assert result["did_it"] == "cant_tell" and not result["credited"]


def test_full_rephrased_retry_keeps_separate_ids_on_a_legacy_review(practice):
    db = practice
    db.save([FIRST_PART, dict(SECOND, comment="we move much faster"), dict(THIRD, intervention_id="i3")])
    offer = retries.pin_offer(db, *SCOPE)
    assert len(offer["instructions"]) == 3
    spoken = LINE.replace("we accelerate", "we move much faster")
    result = _check(db, offer, "rephrased", spoken, _tone(175, 12))
    left, middle, right = result["fragments"]
    assert left["evidence"]["window"] == [1, 2.5] and right["evidence"]["window"] == [9, 10.5]
    assert middle["did_it"] == "yes" and middle["evidence"]["window"] == [4, 7.5]


def test_saved_causes_supply_drafts_without_becoming_completed_support_reviews():
    db = Book()
    del db.moment["first_review"]
    parts = [{"id": p["id"], "start_ms": p["start_ms"], "end_ms": p["end_ms"], "cause": "searching"}
             for p in (FIRST_PART, THIRD)]
    db.save(parts, fragment_review=None)
    draft = reviews.propose(db, *SCOPE, "f1")
    assert draft["base"] == "v1" and "'say'" in draft["text"]
    assert draft == reviews.propose(db, *SCOPE, "f1")
    assert reviews.propose(db, *SCOPE, "f3")["proposal_id"] != draft["proposal_id"]
    with pytest.raises(Refusal):
        reviews.propose(db, "another", *SCOPE[1:], "f1")
    with pytest.raises(Refusal):
        retries.pin_offer(db, *SCOPE)
    db.save([dict(parts[0], cause="can't tell")], fragment_review=None)
    assert reviews.propose(db, *SCOPE, "f1") is None
    db.save([], fragment_review=None)
    with pytest.raises(Refusal):
        reviews.propose(db, *SCOPE, "f1")
    assert len(db.events) == 2


def test_skip_blocks_overlapping_offers_and_retries_even_after_a_previous_check(practice):
    db = practice
    draft = db.confirm(FIRST_PART)
    full = retries.pin_offer(db, *SCOPE)
    isolated = retries.pin_offer(db, *SCOPE, fragment_id="f1")
    original = _check(db, full, "saved", LINE, _tone(175, 10))
    kept = deepcopy(db.events)
    for start, end, ids in ((21000, 22000, []), (0, 1000, ["f1"])):
        db.other_reviews = [dict(take_id=TAKE, moment_id="another", trembling="skip",
                                 start_ms=start, end_ms=end, excluded_fragment_ids=ids)]
        with pytest.raises(Refusal):
            reviews.propose(db, *SCOPE, "f1")
        with pytest.raises(Refusal):
            retries.pin_offer(db, *SCOPE)
        with pytest.raises(Refusal):
            _check(db, isolated, "blocked", "say this", _tone(175, 2))
        with pytest.raises(Refusal):
            _check(db, full, "saved", LINE, None)
        assert db.events == kept
    assert len(retries.pin_offer(db, *SCOPE, fragment_id="f3")["fragments"]) == 1
    db.other_reviews[0]["trembling"] = "no"
    assert reviews.propose(db, *SCOPE, "f1") == draft
    assert _check(db, full, "saved", LINE, None) == original

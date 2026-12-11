"""
STORY    As a speaker, after a Take with a trembling spot I see one support
         in words, I can skip it, and a try is praised only when the check
         says it worked.
OUTCOME
  O1  The chat payload has the sentence, the line, and the offer, and no
      measure, cause, or decision. A control looks like any other plain retry.
  O2  Skip is not a failure. The offer comes back once, then only the next-Take line.
  O3  Praise comes back only when the check says it worked. Words that are
      only the lead-in are not that check.
PROVES   O1 -> test_a_support_reaches_the_speaker_without_the_decision
         O1 -> test_a_control_reads_as_the_plain_retry
         O2 -> test_a_skip_is_offered_once_more_and_is_not_a_failure
         O3 -> test_praise_only_when_the_check_says_it_worked
         O3 -> test_the_lead_in_is_not_the_line_that_is_checked
WHY      N782 and N785. The chat shows the stored support and nothing under it.
"""
from services.intervention_picker_vv import LADDER_VERSION, replay
from services.tremble_support_chat import for_speaker, note_skip, note_try

_TAKE = "take-1"
_USER = "user-1"
_HIDDEN = (
    "did_it", "steadier", "decision", "ladder_version", "writer_version",
    "suggestion", "also_heard", "measures", "measure", "breath_and_pause",
    "hard_word", "searching", "control", "sampled", "failures", "credited",
    "cause_pick", "rules_version", "cause",
)


class _Book:
    def __init__(self, rows):
        self.rows = [dict(row) for row in rows]

    def list_tremble_ladder(self, user_id):
        return [row for row in self.rows if row.get("user_id") == user_id]

    def insert_tremble_ladder_rows(self, row):
        self.rows.append(dict(row))
        return True


def _support(**over):
    row = {
        "take_id": _TAKE, "user_id": _USER, "spot_id": "spot-1", "moment_id": "clip-1",
        "kind": "support", "sent": True, "support": "coaching", "control": False,
        "text": "Take a breath before this line.", "offer": "Want to try it now?",
        "after_skip": "Next Take, then.", "cause": "unclear", "step": 0,
        "did_it_means": "target_line_present", "ladder_version": LADDER_VERSION,
        "facts": {"target_line": "the line", "lead_in": "once upon a time"},
    }
    row.update(over)
    return row


def _keys(value, found=None):
    found = found if found is not None else []
    if isinstance(value, dict):
        for key, item in value.items():
            found.append(str(key))
            _keys(item, found)
    elif isinstance(value, list):
        for item in value:
            _keys(item, found)
    return found


def _spoken(*words, start=1.0):
    out = []
    at = start
    for word in words:
        out.append({"word": word, "start": at, "end": at + 0.2})
        at += 0.25
    return out


def test_a_support_reaches_the_speaker_without_the_decision():
    body = for_speaker(_Book([_support()]), _USER, _TAKE)
    view = body["support"]
    assert view["text"] == "Take a breath before this line."
    assert view["offer"] == "Want to try it now?"
    assert view["lead_in"] == "once upon a time"
    assert view["target_line"] == "the line"
    assert view["after_skip"] == "Next Take, then."
    names = _keys(body)
    for hidden in _HIDDEN:
        assert hidden not in names


def test_a_control_reads_as_the_plain_retry():
    body = for_speaker(_Book([_support(
        support="plain_retry", control=True, text="Try that line again",
    )]), _USER, _TAKE)
    view = body["support"]
    assert view["text"] == "Try that line again"
    assert view["offer"] == "Want to try it now?"
    assert "control" not in _keys(body)
    coaching = for_speaker(_Book([_support()]), _USER, _TAKE)["support"]
    assert set(view) == set(coaching)


def test_a_skip_is_offered_once_more_and_is_not_a_failure():
    book = _Book([_support()])
    first = note_skip(book, _USER, _TAKE)
    assert first["text"] == "Next Take, then."
    assert first["support"]["text"] == "Take a breath before this line."
    assert "cause" not in _keys(first)
    second = note_skip(book, _USER, _TAKE)
    assert second == {"text": "Next Take, then."}
    assert "support" not in second
    state = replay(book.rows)["spot-1"]
    assert state["failures"] == 0
    assert for_speaker(book, _USER, _TAKE) == {}


def test_praise_only_when_the_check_says_it_worked():
    book = _Book([_support(support="plain_retry", text="Try that line again")])
    quiet = note_try(book, _USER, _TAKE, _spoken("the", "line"))
    assert quiet == {}
    praised = note_try(
        _Book([_support(support="plain_retry", text="Try that line again")]),
        _USER, _TAKE, _spoken("the", "line"),
        reference={"before": 1.0, "after": 0.0, "spread": 1.0},
    )
    assert praised["support"] == "praise"
    assert praised["text"]
    assert "decision" not in _keys(praised)
    assert "measures" not in _keys(praised)


def test_the_lead_in_is_not_the_line_that_is_checked():
    book = _Book([_support()])
    body = note_try(
        book, _USER, _TAKE, _spoken("once", "upon", "a", "time", start=0.0),
        reference={"before": 1.0, "after": 0.0, "spread": 1.0},
    )
    assert body == {}


def test_a_stopped_spot_is_not_shown_again():
    book = _Book([_support(), {
        "take_id": _TAKE, "user_id": _USER, "spot_id": "spot-1", "kind": "check",
        "decision": "praise", "sent": False, "support": "coaching", "cause": "unclear",
        "facts": {"target_line": "the line", "lead_in": "once upon a time"},
        "ladder_version": LADDER_VERSION,
    }])
    assert for_speaker(book, _USER, _TAKE) == {}

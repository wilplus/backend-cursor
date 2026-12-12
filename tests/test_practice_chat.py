"""
STORY: After a Take the speaker sees its moments, taps Practice and tries the line again.
OUTCOME: The rows come shakiest first, with their words, and a moment the
    founder marked "no" is gone. Practice gives Will's line, the founder's
    edit of the draft winning over the ladder's own line. A steadier try gets
    Praise; any other try gets the next line, without limit. A try over 30
    seconds is refused. Another speaker's Take is not found. No payload
    carries a cause, a label, a score or a measure, and the chat's rows never
    move the per-Take ladder.
PROVES: test_moments_come_shakiest_first_and_a_founder_no_is_gone,
    test_practice_uses_the_founders_edit_and_carries_no_cause,
    test_a_steadier_try_earns_praise_and_feeds_memory,
    test_a_try_that_is_not_steadier_gets_the_next_line,
    test_a_try_over_thirty_seconds_is_refused,
    test_another_speakers_take_is_not_found,
    test_chat_rows_do_not_move_the_per_take_ladder.
"""
import json

import pytest

from services import ai_page, intervention_picker_vv as ladder, practice_chat
from services.refusal import Refusal

TAKE = {"id": "11111111-1111-1111-1111-111111111111", "user_id": "u1",
        "recording_id": "rec", "analysis_state": "ready"}
MOMENTS = [
    {"id": "m1", "start_ms": 1000, "end_ms": 3000, "rules": "vv-picker-1"},
    {"id": "m2", "start_ms": 4000, "end_ms": 6000, "rules": "vv-picker-1"},
    {"id": "m3", "start_ms": 7000, "end_ms": 9000, "rules": "vv-picker-1"},
]
WORDS = [
    {"word": "We", "start": 0.2, "end": 0.5}, {"word": "grew", "start": 0.6, "end": 0.9},
    {"word": "growth", "start": 1.1, "end": 1.5}, {"word": "came", "start": 1.6, "end": 2.0},
    {"word": "slowly", "start": 4.1, "end": 4.6}, {"word": "then", "start": 7.2, "end": 7.5},
]
FORBIDDEN = ("cause", "label", "score", "measure", "suggestion", "steadier", "decision", "breath", "searching")


class _Db:
    def __init__(self):
        self.ladder = []
        self.drafts = []

    def v2_get_session_by_id(self, take_id):
        return dict(TAKE) if take_id == TAKE["id"] else None

    def list_tremble_ladder(self, user_id):
        return [row for row in self.ladder if row.get("user_id") == user_id]

    def insert_tremble_ladder_rows(self, row):
        key = tuple(row.get(name) for name in ("take_id", "spot_id", "kind", "step", "ladder_version"))
        if any(tuple(have.get(name) for name in ("take_id", "spot_id", "kind", "step", "ladder_version")) == key
               for have in self.ladder):
            return False
        self.ladder.append(dict(row))
        return True

    def list_tremble_drafts(self, **eq):
        return [row for row in self.drafts if all(row.get(key) == value for key, value in eq.items())]

    def insert_tremble_drafts(self, row):
        self.drafts.append(dict(row))
        return True


@pytest.fixture
def chat(monkeypatch):
    database = _Db()
    labels = {"m3": {"trembling": "no"}, "m1": {"trembling": "yes", "cause": "searching"}}
    scores = {"m1": 0.4, "m2": 0.9, "m3": 0.95}
    state = {"labels": labels, "scores": scores, "remembered": []}

    def report(_db, _take, extra=None):
        found = {clip: {"score": value} for clip, value in state["scores"].items()}
        if extra and "try" in state:
            found[practice_chat.TRY_CLIP] = {"score": state["try"]}
        return [{"id": "s", "words": WORDS}], {"suggestions": found}

    # ai_page ranks the kept moments shakiest first; the chat keeps that order.
    ranked_order = [MOMENTS[1], MOMENTS[0], MOMENTS[2]]
    monkeypatch.setattr(ai_page, "_ensure_moments", lambda *_a: [dict(m) for m in ranked_order])
    monkeypatch.setattr(ai_page, "_latest", lambda *_a: state["labels"])
    monkeypatch.setattr(ai_page, "picker_report", report)
    monkeypatch.setattr(ai_page, "_snippets", lambda *_a: [{"id": "s", "words": WORDS}])
    monkeypatch.setattr(ai_page, "_playback", lambda *_a: ("https://audio.example/take", 10000))
    monkeypatch.setattr(ladder, "_write_support", lambda *_a, **_k: {})
    monkeypatch.setattr(ladder, "_remember", lambda _d, user, take, row: state["remembered"].append(row))
    return database, state


def _clean(payload):
    text = json.dumps(payload).lower()
    for word in FORBIDDEN:
        assert word not in text, word


def test_moments_come_shakiest_first_and_a_founder_no_is_gone(chat):
    database, _ = chat
    payload = practice_chat.moments(database, "u1", TAKE["id"])
    assert [moment["id"] for moment in payload["moments"]] == ["m2", "m1"]
    assert payload["moments"][1]["words"] == "growth came"
    _clean(payload)


def test_practice_uses_the_founders_edit_and_carries_no_cause(chat):
    database, _ = chat
    database.drafts.append({"take_id": TAKE["id"], "moment_id": "m1", "cause": "searching",
                            "writer_version": ladder.WRITER_VERSION, "kind": "coaching",
                            "text": "Begin with the first word you know.", "edited": True})
    payload = practice_chat.practice(database, "u1", TAKE["id"], "m1")
    assert payload["line"] == "Begin with the first word you know."
    _clean(payload)


def test_a_steadier_try_earns_praise_and_feeds_memory(chat):
    database, state = chat
    practice_chat.practice(database, "u1", TAKE["id"], "m2")
    state["try"] = 0.1
    payload = practice_chat.try_line(database, "u1", TAKE["id"], "m2", heard="slowly",
                                     words=[], suite={"version": 1}, duration_ms=4000)
    assert payload["heard"] == "slowly"
    assert payload["line"]
    assert [row["decision"] for row in state["remembered"]] == ["praise"]
    _clean(payload)


def test_a_try_that_is_not_steadier_gets_the_next_line(chat):
    database, state = chat
    first = practice_chat.practice(database, "u1", TAKE["id"], "m1")["line"]
    state["try"] = 0.39
    for _ in range(4):
        payload = practice_chat.try_line(database, "u1", TAKE["id"], "m1", heard="growth came",
                                         words=[], suite={"version": 1}, duration_ms=3000)
        assert payload["line"]
        _clean(payload)
    supports = [row for row in database.ladder if row["kind"] == "support"]
    assert len(supports) == 5 and supports[0]["text"] == first
    assert state["remembered"] == []


def test_a_try_over_thirty_seconds_is_refused(chat):
    database, _ = chat
    with pytest.raises(Refusal) as refused:
        practice_chat.try_line(database, "u1", TAKE["id"], "m1", heard="x", words=[],
                               suite=None, duration_ms=30001)
    assert refused.value.status == 413


def test_another_speakers_take_is_not_found(chat):
    database, _ = chat
    for call in (lambda: practice_chat.moments(database, "u2", TAKE["id"]),
                 lambda: practice_chat.practice(database, "u2", TAKE["id"], "m1"),
                 lambda: practice_chat.practice(database, "u1", TAKE["id"], "m3")):
        with pytest.raises(Refusal) as refused:
            call()
        assert refused.value.status == 404


def test_chat_rows_do_not_move_the_per_take_ladder(chat):
    database, _ = chat
    practice_chat.practice(database, "u1", TAKE["id"], "m1")
    assert database.ladder and ladder.replay(database.ladder) == {}

"""
STORY: After a Take the speaker sees its moments, taps Practice and tries the line again.
OUTCOME: The rows come shakiest first, with their words, and a moment the
    founder marked "no" remains for listening. Comparable steady passages can be replayed. Practice gives Will's line, the founder's
    edit of the draft winning over the ladder's own line. A steadier try gets
    Praise; any other try gets the next line, without limit. A try over 30
    seconds is refused. Another speaker's Take is not found. No payload
    carries a cause, a label, a score or a measure, and the chat's rows never
    move the per-Take ladder. A reviewed fragment controls playback and the
    next instruction. A blind correction overrides any private guess.
PROVES: test_moments_come_shakiest_first_and_steady_passages_remain,
    test_practice_uses_the_founders_edit_and_carries_no_cause,
    test_reviewed_fragment_is_used_for_playback_coaching_and_the_try,
    test_correction_overrides_a_guess_and_uncertainty_never_falls_through,
    test_a_steadier_try_earns_praise_and_feeds_memory,
    test_a_try_that_is_not_steadier_gets_the_next_line,
    test_a_try_over_thirty_seconds_is_refused,
    test_another_speakers_take_is_not_found,
    test_chat_rows_do_not_move_the_per_take_ladder.
"""
import json
import numpy as np
from services import practice_vv as vv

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
        return [{"id": "s", "words": WORDS}], {"suggestions": found}

    monkeypatch.setattr(ai_page, "_ensure_moments", lambda *_a: [dict(m) for m in MOMENTS])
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


def test_moments_come_shakiest_first_and_steady_passages_remain(chat):
    database, _ = chat
    payload = practice_chat.moments(database, "u1", TAKE["id"])
    assert [moment["id"] for moment in payload["moments"]] == ["m2", "m1", "m3"]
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


def test_reviewed_fragment_is_used_for_playback_coaching_and_the_try(chat, monkeypatch):
    database, state = chat
    # Keep full playback for context. Both Practice buttons target the confirmed words.
    state["labels"]["m1"].update(fragment_start_ms=1660, fragment_end_ms=1890)
    payload = practice_chat.moments(database, "u1", TAKE["id"])
    found = payload["moments"][1]
    assert found["words"] == "growth came"
    assert found["fragments"] == [{"id": "m1~1660-1890", "startMs": 1660, "endMs": 1890, "words": "came"}]
    reply = practice_chat.practice(database, "u1", TAKE["id"], "m1")
    assert reply["line"] == "Start with 'came'."
    issued = database.ladder[-1]
    assert issued["facts"]["lead_in"] == "We grew growth"
    assert issued["facts"]["target_line"] == "came"
    assert issued["facts"]["start_ms"] == 1660 and issued["facts"]["end_ms"] == 1890
    practice_chat.practice(database, "u1", TAKE["id"], found["fragments"][0]["id"])
    assert database.ladder[-1]["facts"]["fragment"] == issued["facts"]["fragment"]
    state["labels"]["m1"].update(cause="hard_word", fragment_start_ms=1100, fragment_end_ms=1500)
    practice_chat.practice(database, "u1", TAKE["id"], "m1")
    assert database.ladder[-1]["facts"]["target_line"] == "growth"
    assert database.ladder[-1]["cause"] == "hard_word"
    assert issued["cause"] == "searching" and issued["facts"]["target_line"] == "came"
    with pytest.raises(Refusal):
        practice_chat.practice(database, "u1", TAKE["id"], found["fragments"][0]["id"])
    _clean(payload)
    _clean(reply)


def test_correction_overrides_a_guess_and_uncertainty_never_falls_through(chat, monkeypatch):
    database, state = chat
    monkeypatch.setattr(practice_chat.cause_picker_vv, "prediction", lambda *_a: "hard_word")
    reply = practice_chat.practice(database, "u1", TAKE["id"], "m2")
    assert database.ladder[-1]["cause"] == "hard_word"
    _clean(reply)
    monkeypatch.setattr(practice_chat.cause_picker_vv, "prediction", lambda *_a: pytest.fail("already reviewed"))
    state["labels"]["m2"] = {"trembling": "yes", "cause": "searching"}
    assert practice_chat.practice(database, "u1", TAKE["id"], "m2")["line"] == "Start with 'slowly'."
    state["labels"]["m2"]["cause"] = "can't tell"
    assert practice_chat.practice(database, "u1", TAKE["id"], "m2")["line"] == ladder.PLAIN_RETRY
    state["labels"]["m2"] = {"trembling": "no"}
    with pytest.raises(Refusal):
        practice_chat.practice(database, "u1", TAKE["id"], "m2")


def _ready(chat, monkeypatch, mid="m2"):
    db, state = chat
    values = dict.fromkeys(vv.vv_baseline.TREMBLE_CUES, 1.)
    state["labels"][mid] = {"trembling": "yes", "cause": "hard_word"}
    monkeypatch.setattr(vv, "snapshot", lambda *_: {
        "original": values, "reason": None, "normal": {}, "before": {"word": "slowly", "syllable_seconds": .2},
        "reference": {"spread": values, "target": dict.fromkeys(values, 0.)}})
    monkeypatch.setattr(vv, "cues", lambda pcm, a, b: (dict.fromkeys(values, float(pcm[round(a*16000)])), None))
    return practice_chat.practice(db, "u1", TAKE["id"], mid)["turn"]


def _send(db, turn, retry="r", end=.7, value=0., words=None, mid="m2"):
    return practice_chat.try_line(db, "u1", TAKE["id"], mid, heard="slowly", turn=turn, retry=retry,
        words=[{"word": "slowly", "start": .1, "end": end}] if words is None else words,
        pcm=np.full(160000, value, dtype="float32"), duration_ms=10000)


def test_a_steadier_try_earns_praise_and_feeds_memory(chat, monkeypatch):
    db, state = chat
    turn = _ready(chat, monkeypatch)
    state["labels"]["m2"] = {"trembling": "no"}
    payload = _send(db, turn)
    assert _send(db, turn) == payload
    assert len(state["remembered"]) == 1
    assert state["remembered"][0]["decision"] == "praise"
    assert set(payload) == {"moment_id", "heard", "line", "turn"}
    _clean(payload)


def test_a_try_that_is_not_steadier_gets_the_next_line(chat, monkeypatch):
    db, state = chat
    turn = _ready(chat, monkeypatch)
    for n in range(5):
        payload = _send(db, turn, str(n), value=1.)
        assert payload["line"]
        assert db.ladder[-1]["did_it"] == "yes" and db.ladder[-1]["steadier"] == "no"
        _clean(payload)
        turn = payload["turn"]
    assert not state["remembered"]


def test_praise_without_credit_and_missing_evidence(chat, monkeypatch):
    db, state = chat
    turn = _ready(chat, monkeypatch)
    assert "steadier" in _send(db, turn, end=.3)["line"]
    assert db.ladder[-1]["decision"] == "no_credit"
    _send(db, turn, "missing", words=[])
    assert db.ladder[-1]["steadier"] == db.ladder[-1]["did_it"] == "cant_tell"
    assert not state["remembered"]


def test_three_fragments_match_only_target(chat, monkeypatch):
    db, state = chat
    monkeypatch.setitem(MOMENTS[1], "start_ms", 1000)
    monkeypatch.setitem(MOMENTS[1], "end_ms", 9000)
    monkeypatch.setitem(MOMENTS[1], "fragments", [
        {"fragment_start_ms": a, "fragment_end_ms": b, "suggestion": "hard_word"}
        for a,b in [(1100,2000),(4100,4600),(7200,7500)]])
    mid = "m2~4100-4600"
    _ready(chat, monkeypatch)
    turn = practice_chat.practice(db, "u1", TAKE["id"], mid)["turn"]
    pcm = np.zeros(160000, dtype="float32")
    pcm[64000:75000] = 1
    practice_chat.try_line(db, "u1", TAKE["id"], mid, heard="all", turn=turn, retry="full",
                           words=WORDS, pcm=pcm, duration_ms=10000)
    full = db.ladder[-1]
    _send(db, turn, "part", end=.6, value=1., mid=mid)
    assert full["steadier"] == db.ladder[-1]["steadier"] == "no"
    assert full["payload"]["distance"] == db.ladder[-1]["payload"]["distance"]
    assert not state["remembered"]


def test_a_try_over_thirty_seconds_is_refused(chat):
    database, _ = chat
    with pytest.raises(Refusal) as refused:
        practice_chat.try_line(database, "u1", TAKE["id"], "m1", heard="x", words=[],
                               pcm=None, turn="", retry="", duration_ms=30001)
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


def test_shared_reference_and_degraded_recordings():
    raw = dict.fromkeys(vv.vv_baseline.TREMBLE_CUES, 4.)
    ref = {"target": dict.fromkeys(raw, 2.), "spread": dict.fromkeys(raw, 2.)}
    after = dict.fromkeys(raw, 3.)
    after["pitch_mean_st"] = None
    ref["spread"]["shimmer_local"] = 0
    score = vv.distances(raw, after, ref)
    assert score["before"] == 1 and score["after"] == .5 and len(score["keys"]) == 3
    assert vv.distances(raw, after, None) is None
    after["hnr_db"] = float("nan")
    assert vv.distances(raw, after, ref) is None
    assert vv.cues(np.ones(16000), 0, 1)[1] == "clipped"
    assert vv.cues(np.ones(16000), 0, .1)[1] == "short"
    assert vv.align(WORDS + WORDS, ["slowly"]) is None


@pytest.mark.parametrize("rule,line,draft,spoken,silence,expected", [
    ("pause_before_target", "we grow", "", "today we grow", True, "yes"),
    ("pause_before_target", "we grow", "", "today we grow", False, "no"),
    ("split_with_sentence_end", "today we grow", "Today. We grow.", "today we grow", True, "yes"),
    ("split_with_sentence_end", "today we grow", "Today. We grow.", "today we grow", False, "no"),
    ("new_word_in_old_out", "we accelerate", "we hurry", "we hurry", False, "yes"),
    ("new_word_in_old_out", "we accelerate", "we hurry", "we accelerate", False, "no"),
    ("hesitation_within_usual", "we grow", "", "today we grow", True, "yes"),
])
def test_instruction_independent_of_missing_reference(monkeypatch, rule, line, draft, spoken, silence, expected):
    normal = {"mid_sentence_gap": {"middle": .6 if "hesitation" in rule else .25, "n": 10}}
    row = {"facts": {"target_line": line, "left": 0, "right": 0, "old_word": "accelerate",
                     "easier_word": "hurry"}, "text": draft or "Try that line again", "did_it_means": rule,
           "support": "rephrase" if draft else "coaching",
           "payload": {"original": {}, "reference": None, "reason": None, "normal": normal, "before": {}}}
    pcm = np.full(48000, .2, dtype="float32")
    if silence:
        pcm[8000:16000] = 0
    words = [{"word": token, "start": i, "end": i+.5} for i, token in enumerate(spoken.split())]
    monkeypatch.setattr(vv, "cues", lambda *_: ({}, None))
    result, _ = vv.evaluate(row, words, pcm)
    assert result["did_it"] == expected
    assert result["steadier"] == "cant_tell" and not result["credited"]


def test_real_vv_slice_and_replay_before_transcription(chat, monkeypatch):
    db, state = chat
    # Controlled audio, with no picker or network. A different pitch moves toward the same reference.
    def tone(hz, seconds):
        return (.15 * np.sin(np.arange(int(16000*seconds))*2*np.pi*hz/16000)).astype("float32")
    state["labels"]["m2"] = {"trembling": "yes", "cause": "hard_word"}
    monkeypatch.setattr(ai_page, "_recording", lambda *_: {"storage_path": "test"})
    monkeypatch.setattr(vv.vv_suite, "_recording_pcm", lambda _: tone(230, 6))
    monkeypatch.setattr(vv.vv_baseline, "usual", lambda *a, **k: None)
    retry = tone(175, 1)
    target, reason = vv.cues(retry, .1, .9)
    assert not reason
    monkeypatch.setattr(vv.vv_baseline, "tremble_reference",
                        lambda *_: {"target": target, "spread": dict.fromkeys(target, 1.)})
    monkeypatch.setattr(ai_page, "picker_report", lambda *_: pytest.fail("ran the picker"))
    turn = practice_chat.practice(db, "u1", TAKE["id"], "m2")["turn"]
    ready = practice_chat.prepare_try(db, "u1", TAKE["id"], "m2", turn, "upload")
    reply = practice_chat.try_line(db, "u1", TAKE["id"], "m2", heard="slowly", turn=turn,
        retry="upload", pcm=retry, duration_ms=1000, prepared=ready,
        words=[{"word": "slowly", "start": .1, "end": .9}])
    assert len(state["remembered"]) == 1
    assert practice_chat.prepare_try(db, "u1", TAKE["id"], "m2", turn, "upload")[2] == reply
    with pytest.raises(Refusal):
        practice_chat.prepare_try(db, "u1", TAKE["id"], "m1", turn, "upload")
    json.dumps(db.ladder, allow_nan=False)
    _clean(reply)


def test_review_does_not_hide_other_passages_or_change_a_retry(chat, monkeypatch):
    db, state = chat
    monkeypatch.setitem(MOMENTS[1], "start_ms", 1000)
    monkeypatch.setitem(MOMENTS[1], "end_ms", 9000)
    state["labels"]["m2"] = {"trembling": "yes", "cause": "hard_word",
                             "fragment_start_ms": 4100, "fragment_end_ms": 4600}
    moment = practice_chat.moments(db, "u1", TAKE["id"])["moments"][0]
    assert [part["words"] for part in moment["fragments"]] == ["slowly", "growth came", "then"]
    turn = practice_chat.practice(db, "u1", TAKE["id"], "m2")["turn"]
    assert db.ladder[-1]["facts"]["target_line"] == "slowly"
    state["labels"]["m2"]["cause"] = "searching"
    neutral = _send(db, turn, words=[])
    assert neutral["line"] == ladder.PLAIN_RETRY
    assert db.ladder[-1]["cause"] == "hard_word"
    assert db.ladder[-1]["payload"]["next"]["did_it_means"] == "slower_and_no_filler"


def test_steady_comparison_is_local_comparable_and_optional(chat, monkeypatch):
    db, state = chat
    state["labels"]["m2"] = {"trembling": "no"}
    words = WORDS + [{"word": "came", "start": 4.7, "end": 5.1},
                     {"word": "growth", "start": 7.6, "end": 8.1},
                     {"word": "came", "start": 8.2, "end": 8.7}]
    clips = [{"id": m["id"], "words": words if not i else [],
              "metrics": {"vv": {"vocal": {"hnr_db": 14, "loudness_mean_db": 65}}}}
             for i, m in enumerate(MOMENTS)]
    monkeypatch.setattr(ai_page, "picker_report", lambda *_: (clips, {}))
    def rows():
        payload = practice_chat.moments(db, "u1", TAKE["id"])
        _clean(payload)
        return payload["moments"]
    result = rows()
    assert result[0]["example"] == {"startMs": 4000, "endMs": 6000, "words": "slowly came"}
    assert all(r["listenOnly"] and "example" not in r for r in result[1:])
    clips[1]["metrics"]["vv"]["vocal"]["hnr_db"] = 0
    assert rows()[0]["example"]["startMs"] == 7000
    clips[2]["metrics"] = {}
    assert "example" not in rows()[0]
    state["labels"].pop("m2")
    clips[1]["metrics"]["vv"]["vocal"]["hnr_db"] = 10
    assert "example" not in rows()[0]
    db.get_take_steady_pick = lambda _: {"answer": "a", "candidates": [{"label": "a", "snippet_id": "m2"}]}
    assert rows()[0]["example"]["startMs"] == 4000
    monkeypatch.setitem(MOMENTS[1], "start_ms", 2800)
    assert "example" not in rows()[0]

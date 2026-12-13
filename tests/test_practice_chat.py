"""
STORY: After a Take the speaker sees its moments, taps Practice and tries the line again.
OUTCOME: The rows come shakiest first, with their words, and a moment the
    founder marked "no" remains for listening. Comparable steady passages can be replayed. Practice gives Will's line and keeps
    private draft edits off the speaker's screen. A steadier try gets
    Praise; any other try gets the next line, without limit. A try over 30
    seconds is refused. Another speaker's Take is not found. No payload
    carries a cause, a label, a score or a measure, and the chat's rows never
    move the per-Take ladder. A reviewed fragment controls playback and the
    next instruction. A blind correction overrides any private guess.
    Each assigned phrase is checked separately. Only shared answers for
    this speaker appear. Unclear matches earn no credit. The writer combines
    verified actions and the next instruction in a single reply.
PROVES: test_moments_come_shakiest_first_and_steady_passages_remain,
    test_steady_comparison_is_local_comparable_and_optional,
    test_skip_blocks_cached_and_new_coaching,
    test_skip_follows_reused_audio_and_identity_across_moments,
    test_withdrawn_shared_clip_does_not_offer_a_generated_replacement,
    test_retry_does_not_use_a_withdrawn_comparison,
    test_skip_during_writing_withholds_the_instruction,
    test_legacy_practice_keeps_the_founders_edit_and_cause_private,
    test_one_recording_checks_each_instruction_and_returns_one_reply,
    test_phrase_only_scope_and_missing_evidence_are_private,
    test_explicit_recipient_and_audio_bounds_control_fragment_delivery,
    test_repeated_words_need_unambiguous_context,
    test_writer_receives_only_verified_actions_once_per_try,
    test_confirmed_ranges_pin_separate_instructions_without_review_text,
    test_unaligned_shared_audio_keeps_its_comment_without_a_quote,
    test_try_route_checks_consent_and_scopes_retries_before_transcription,
    test_a_negative_writer_verdict_never_reaches_the_speaker,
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


def test_legacy_practice_keeps_the_founders_edit_and_cause_private(chat):
    database, _ = chat
    database.drafts.append({"take_id": TAKE["id"], "moment_id": "m1", "cause": "searching",
                            "writer_version": ladder.WRITER_VERSION, "kind": "coaching",
                            "text": "Begin with the first word you know.", "edited": True})
    payload = practice_chat.practice(database, "u1", TAKE["id"], "m1")
    assert payload["line"] == "Start with 'growth'."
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


def test_skip_blocks_cached_and_new_coaching(chat):
    db, state = chat
    take = TAKE["id"]
    turn = practice_chat.practice(db, "u1", take, "m1", whole=True)["turn"]
    prepared = practice_chat.prepare_try(db, "u1", take, "m1", turn, "pending")
    issued = len(db.ladder)
    state["labels"]["m1"] = {"trembling": "skip"}
    row = next(m for m in practice_chat.moments(db, "u1", take)["moments"] if m["id"] == "m1")
    assert row["listenOnly"] and not row["fragments"] and "example" not in row
    assert "skip" not in json.dumps(row)
    for mid, whole in (("m1", True), ("m1", False), ("m1~1000-3000", False)):
        with pytest.raises(Refusal):
            practice_chat.practice(db, "u1", take, mid, whole=whole)
    with pytest.raises(Refusal):
        practice_chat.prepare_try(db, "u1", take, "m1", turn, "fresh")
    with pytest.raises(Refusal):
        practice_chat.try_line(db, "u1", take, "m1", heard="", words=[], pcm=None,
                               duration_ms=900, turn=turn, retry="pending", prepared=prepared)
    assert len(db.ladder) == issued
    state["labels"]["m1"] = {"trembling": "yes", "cause": "searching"}
    assert practice_chat.practice(db, "u1", take, "m1", whole=True)["turn"] != turn


def test_skip_during_writing_withholds_the_instruction(chat, monkeypatch):
    db, state = chat
    from services import practice_moment
    original = practice_moment._prompt
    def during_write(*args, **kwargs):
        part = original(*args, **kwargs)
        state["labels"]["m1"] = {"trembling": "skip"}
        return part
    monkeypatch.setattr(practice_moment, "_prompt", during_write)
    with pytest.raises(Refusal):
        practice_chat.practice(db, "u1", TAKE["id"], "m1", whole=True)
    assert state["labels"]["m1"]["trembling"] == "skip"
    assert not db.ladder and not db.drafts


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
    # Even a prior steady pick or a new automatic suggestion cannot reverse a Skip.
    state["labels"]["m2"] = {"trembling": "skip"}
    skipped = rows()
    assert "example" not in skipped[0]
    assert next(m for m in skipped if m["id"] == "m2")["listenOnly"]
    monkeypatch.setattr(ai_page, "picker_report", lambda *_: (clips, {"suggestions": {"m2": {"score": 2}}}))
    assert all("example" not in m for m in rows())
    monkeypatch.setattr(ai_page, "picker_report", lambda *_: (clips, {}))
    state["labels"].pop("m2")
    monkeypatch.setitem(MOMENTS[1], "start_ms", 2800)
    assert "example" not in rows()[0]


def _whole(chat, monkeypatch):
    db, state = chat
    monkeypatch.setitem(MOMENTS[0], "end_ms", 6000)
    monkeypatch.setitem(MOMENTS[0], "fragments", [
        {"fragment_id": "later", "fragment_start_ms": 4100, "fragment_end_ms": 4600, "suggestion": "hard_word"},
        {"fragment_id": "first", "fragment_start_ms": 1100, "fragment_end_ms": 1500, "suggestion": "hard_word"},
    ])
    state["labels"]["m1"].update(cause="hard_word", fragment_start_ms=1100, fragment_end_ms=1500,
                                    fragments=[{"id": "secret", "comment": "unshared secret"}])
    db.drafts.append({"take_id": TAKE["id"], "moment_id": "m1", "cause": "hard_word", "edited": True,
                      "kind": "coaching", "writer_version": ladder.WRITER_VERSION, "text": "Private draft."})
    values = dict.fromkeys(vv.vv_baseline.TREMBLE_CUES, 1.)
    monkeypatch.setattr(vv, "source", lambda *_: (None, [], {}))
    monkeypatch.setattr(vv, "snapshot", lambda _db, _take, facts, words, **kw: {
        "original": values, "reason": None, "normal": {},
        "before": {"word": facts["target_line"], "syllable_seconds": .05},
        "reference": {"spread": values, "target": dict.fromkeys(values, 0.)}})
    monkeypatch.setattr(vv, "cues", lambda pcm, a, b: (dict.fromkeys(values, float(pcm[round(a*16000)])), None))
    from config import Config
    monkeypatch.setattr(Config, "MISTRAL_API_KEY", "")
    return practice_chat.practice(db, "u1", TAKE["id"], "m1", whole=True)


def test_skip_follows_reused_audio_and_identity_across_moments(chat, monkeypatch):
    db, state = chat
    tid = TAKE["id"]
    old = _whole(chat, monkeypatch)
    def prepare(opened, key):
        return practice_chat.prepare_try(db, "u1", tid, "m1", opened["turn"], "retry", key)
    def listed():
        return next(m for m in practice_chat.moments(db, "u1", tid)["moments"] if m["id"] == "m1")
    state["labels"]["m2"] = {"trembling": "skip", "start_ms": 4000, "end_ms": 6000}
    for key in (None, "later"):
        with pytest.raises(Refusal):
            prepare(old, key)
    item = listed()
    assert item["fragmentOnly"] and [p["id"] for p in item["fragments"]] == ["first"]
    partial = practice_chat.practice(db, "u1", tid, "m1", whole=True)
    assert partial["fragmentOnly"] and [p["id"] for p in partial["fragments"]] == ["first"]
    with pytest.raises(Refusal):
        prepare(partial, None)
    prepared = prepare(partial, "first")
    state["labels"]["m3"] = {"trembling": "skip", "start_ms": 7000, "end_ms": 9000,
                              "excluded_fragment_ids": ["first"]}
    assert listed()["listenOnly"] and not listed()["fragments"]
    with pytest.raises(Refusal):
        practice_chat.try_line(db, "u1", tid, "m1", turn=partial["turn"], retry="retry",
                               fragment="first", heard="", words=[], pcm=None, duration_ms=1000, prepared=prepared)
    with pytest.raises(Refusal):
        practice_chat.practice(db, "u1", tid, "m1", whole=True)
    state["labels"]["m3"] = {"trembling": "no"}
    assert listed()["fragmentOnly"]
    state["labels"]["m2"] = {"trembling": "no"}
    assert not listed().get("fragmentOnly")
    assert len(practice_chat.practice(db, "u1", tid, "m1", whole=True)["fragments"]) == 2


def test_withdrawn_shared_clip_does_not_offer_a_generated_replacement(chat, monkeypatch):
    db, state = chat
    _whole(chat, monkeypatch)
    tid = TAKE["id"]
    db.list_exercise_coach_requests_for_take = lambda _: {"s": {
        "snippet_id": "s", "owner_user_id": "u1", "take_session_id": tid, "resolution": "note_written",
        "shared_at": "today", "answer_text": "Shared before Skip"}}
    clips = [{"id": "s", "start_offset_ms": 4100, "duration_ms": 500, "words": WORDS}]
    monkeypatch.setattr(ai_page, "_snippets", lambda *_: clips)
    monkeypatch.setattr(ai_page, "picker_report", lambda *_: (clips, {}))
    state["labels"]["m2"] = {"trembling": "skip", "start_ms": 4000, "end_ms": 6000}
    rows = practice_chat.moments(db, "u1", tid)["moments"]
    assert next(m for m in rows if m["id"] == "m1")["listenOnly"]
    with pytest.raises(Refusal):
        practice_chat.practice(db, "u1", tid, "m1", whole=True)


def test_retry_does_not_use_a_withdrawn_comparison(chat, monkeypatch):
    db, state = chat
    opened = _whole(chat, monkeypatch)
    for part in db.ladder[0]["payload"]["parts"]:
        part["payload"]["reference"]["source"] = "steady"
    monkeypatch.setattr(vv.vv_baseline, "tremble_reference", lambda *_: None)
    practice_chat.try_line(db, "u1", TAKE["id"], "m1", turn=opened["turn"], retry="r",
                           heard="growth came slowly", words=WORDS[2:5], pcm=np.zeros(100000), duration_ms=6000)
    saved = db.ladder[-1]["payload"]
    assert not state["remembered"]
    assert all(p["payload"]["reference"] is None for p in saved["snapshot"]["parts"])
    assert all(c["outcome"]["steadier"] == "cant_tell" for c in saved["checks"].values())


def test_one_recording_checks_each_instruction_and_returns_one_reply(chat, monkeypatch):
    db, state = chat
    opened = _whole(chat, monkeypatch)
    assert [p["id"] for p in opened["fragments"]] == ["first", "later"]
    assert [p["words"] for p in opened["fragments"]] == ["growth", "slowly"]
    assert "secret" not in json.dumps(opened) and "Private" not in json.dumps(opened)
    _clean(opened)
    audio = np.zeros(100000, dtype="float32")
    audio[60000:] = 1
    def send(turn, key):
        return practice_chat.try_line(db, "u1", TAKE["id"], "m1", turn=turn, retry=key,
            heard="growth came slowly", words=WORDS[2:5], pcm=audio, duration_ms=6000)
    reply = send(opened["turn"], "a")
    assert send(opened["turn"], "a") == reply
    assert [r["facts"]["fragment"] for r in state["remembered"]] == ["first"]
    assert reply["line"] == "You landed the word. Say it slower, every sound clear."
    assert reply["focus"] == [{"start": 2, "end": 3}]
    checks = db.ladder[-1]["payload"]["checks"]
    assert checks["first"]["outcome"]["steadier"] == "yes"
    assert checks["later"]["outcome"]["steadier"] == "no"
    _clean(reply)
    # A new label cannot change any instruction that the speaker already received.
    state["labels"]["m1"] = {"trembling": "no"}
    audio[:] = 0
    assert send(reply["turn"], "b")["line"] == "You landed the word."
    assert len(state["remembered"]) == 3
    json.dumps(db.ladder, allow_nan=False)


def test_phrase_only_scope_and_missing_evidence_are_private(chat, monkeypatch):
    db, state = chat
    turn = _whole(chat, monkeypatch)["turn"]
    def isolated(key, retry, token):
        return practice_chat.try_line(db, "u1", TAKE["id"], "m1", turn=token, retry=retry,
            heard="", words=[], pcm=None, duration_ms=1000, fragment=key)
    with pytest.raises(Refusal):
        isolated("unknown", "bad", turn)
    reply = isolated("later", "c", turn)
    assert reply["line"] == ladder.PLAIN_RETRY and not state["remembered"]
    assert list(db.ladder[-1]["payload"]["checks"]) == ["later"]
    assert len(db.ladder[-1]["payload"]["snapshot"]["parts"]) == 2
    with pytest.raises(Refusal):
        isolated("first", "c", turn)
    _clean(reply)


def test_explicit_recipient_and_audio_bounds_control_fragment_delivery(chat, monkeypatch):
    db, _ = chat
    rows = {key: {"snippet_id": key, "owner_user_id": "u1", "take_session_id": TAKE["id"],
                  "resolution": "note_written", "shared_at": "today", "answer_text": "Shared " + key,
                  "draft": "Private draft"} for key in ["a", "b", "c", "d", "e"]}
    rows["c"]["shared_at"] = None
    rows["d"]["owner_user_id"] = "else"
    rows["e"]["take_session_id"] = "else"
    db.list_exercise_coach_requests_for_take = lambda _: rows
    snippets = [{"id": key, "start_offset_ms": 1100 if key != "a" else 1600,
                 "duration_ms": 400, "words": WORDS} for key in rows]
    monkeypatch.setattr(ai_page, "_snippets", lambda *_: snippets)
    opened = _whole(chat, monkeypatch)
    assert [(p["line"], p["words"]) for p in opened["fragments"]] == [
        ("Shared b", "growth"), ("Shared a", "came")]
    assert "Private" not in json.dumps(opened)
    _clean(opened)
    db.v2_get_session_by_id = lambda _: {**TAKE, "source": "training_import"}
    with pytest.raises(Refusal):
        practice_chat.practice(db, "u1", TAKE["id"], "m1", whole=True)


def test_repeated_words_need_unambiguous_context(chat, monkeypatch):
    db, _ = chat
    words = [dict(w) for w in WORDS[2:5]]
    words[0]["word"] = "slowly"
    monkeypatch.setattr(ai_page, "_snippets", lambda *_: [{"id": "s", "words": words}])
    turn = _whole(chat, monkeypatch)["turn"]
    practice_chat.try_line(db, "u1", TAKE["id"], "m1", turn=turn, retry="repeated",
                           heard="slowly came slowly", words=words, pcm=np.zeros(80000), duration_ms=5000)
    checks = db.ladder[-1]["payload"]["checks"]
    assert checks["first"]["evidence"]["window"] == [1.1, 1.5]
    assert checks["later"]["evidence"]["window"] == [4.1, 4.6]
    reply = practice_chat.try_line(db, "u1", TAKE["id"], "m1", turn=turn, retry="ambiguous",
                                   heard="slowly", words=words[:1], pcm=np.zeros(80000), duration_ms=5000)
    assert reply["line"] == ladder.PLAIN_RETRY
    assert all(not c["evidence"]["window"] for c in db.ladder[-1]["payload"]["checks"].values())


def test_writer_receives_only_verified_actions_once_per_try(chat, monkeypatch):
    from config import Config
    from types import SimpleNamespace
    db, _ = chat
    opened = _whole(chat, monkeypatch)
    calls = []

    def writer(_db, choice, asked, prompt, system):
        calls.append((choice, asked, json.loads(prompt.split("Data: ")[1])))
        return SimpleNamespace(text="You gave the word room. Say it slower, every sound clear.")

    monkeypatch.setattr(Config, "MISTRAL_API_KEY", "unused")
    monkeypatch.setattr(ladder, "_authorized_line", writer)
    audio = np.zeros(100000, dtype="float32")
    audio[60000:] = 1
    for _ in range(2):
        reply = practice_chat.try_line(db, "u1", TAKE["id"], "m1", turn=opened["turn"], retry="saved",
            heard="growth came slowly", words=WORDS[2:5], pcm=audio, duration_ms=6000)
        assert reply["line"] == "You gave the word room. Say it slower, every sound clear."
    assert calls == [({"take_id": TAKE["id"], "spot_id": "retry:saved"}, "praise", {
        "verified": [{"words": "growth", "followed": opened["fragments"][0]["line"]}],
        "next": "Say it slower, every sound clear."})]


def test_confirmed_ranges_pin_separate_instructions_without_review_text(chat, monkeypatch):
    db, state = chat
    _whole(chat, monkeypatch)
    label = state["labels"]["m1"]
    label["fragments"] = [
        {"id": "second", "start_ms": 1600, "end_ms": 2000, "cause": "searching", "comment": "private"},
        {"id": "opening", "start_ms": 1100, "end_ms": 1800, "cause": "hard_word", "draft": "hidden"},
    ]
    spots = []
    def write(_db, choice, support):
        spots.append(choice["spot_id"])
        return {}
    monkeypatch.setattr(ladder, "_write_support", write)
    reply = practice_chat.practice(db, "u1", TAKE["id"], "m1", whole=True)
    assert [p["words"] for p in reply["fragments"]] == ["growth came", "came"]
    assert reply["fragments"][1]["line"] == "Start with 'came'."
    assert len(set(spots)) == 2
    assert [p["cause"] for p in db.ladder[-1]["payload"]["parts"]] == ["hard_word", "searching"]
    assert "private" not in json.dumps(reply) and "hidden" not in json.dumps(reply)
    _clean(reply)
    monkeypatch.delitem(MOMENTS[0], "fragments")
    del label["fragments"]
    single = practice_chat.practice(db, "u1", TAKE["id"], "m1", whole=True)
    assert [p["words"] for p in single["fragments"]] == ["growth"]
    assert len(single["spans"]) == 3


def test_unaligned_shared_audio_keeps_its_comment_without_a_quote(chat, monkeypatch):
    db, _ = chat
    db.list_exercise_coach_requests_for_take = lambda _: {"s": {
        "snippet_id": "s", "owner_user_id": "u1", "take_session_id": TAKE["id"],
        "resolution": "note_written", "shared_at": "today", "answer_text": "Leave a gap."}}
    monkeypatch.setattr(ai_page, "_snippets", lambda *_: [
        {"id": "s", "start_offset_ms": 1300, "duration_ms": 900, "words": []}])
    reply = _whole(chat, monkeypatch)
    assert reply["spans"] == []
    assert reply["fragments"] == [
        {"id": "s", "startMs": 1300, "endMs": 2200, "words": "", "line": "Leave a gap."}]


def test_try_route_checks_consent_and_scopes_retries_before_transcription(chat, monkeypatch):
    from flask import Flask, request
    from inspect import unwrap
    from io import BytesIO
    from types import SimpleNamespace
    from unittest.mock import Mock
    from routes.v2 import practice, voice_notebook
    from services import audio_metrics, will_question

    db, _ = chat
    _whole(chat, monkeypatch)
    app = Flask(__name__)
    authorize = Mock()
    adapter = SimpleNamespace(authorization=SimpleNamespace(require_current=authorize),
                              coordinates=SimpleNamespace(acquisition_principal_id="owner"))
    hear = Mock(return_value=("growth came slowly", 6000, {"words": WORDS[2:5]}))
    monkeypatch.setattr(voice_notebook, "_adapter", lambda _user: adapter)
    monkeypatch.setattr(practice, "db", db)
    monkeypatch.setattr(audio_metrics, "decode_audio_to_pcm", lambda *a, **kw: np.zeros(96000))
    monkeypatch.setattr(will_question, "hear_answer_transcription", hear)
    with app.test_request_context(method="POST", json={"scope": "moment"}):
        request.user_id = "u1"
        response, status = unwrap(practice.v2_practice_moment)(TAKE["id"], "m1")
        assert status == 200 and len(response.json["fragments"]) == 2
        turn = response.json["turn"]

    def upload(**fields):
        data = {"turn": turn, "audio": (BytesIO(b"same audio"), "try.webm"), **fields}
        with app.test_request_context(method="POST", data=data):
            request.user_id = "u1"
            response, status = unwrap(practice.v2_practice_try)(TAKE["id"], "m1")
            return status, response.json
    assert upload(fragment="missing")[0] == 409
    assert not hear.called
    first = upload()
    assert first[0] == 200 and upload() == first
    assert hear.call_count == 1
    isolated = upload(fragment="first")
    assert isolated[0] == 200 and isolated[1]["turn"] != first[1]["turn"]
    assert hear.call_count == 2
    assert authorize.call_count == 5
    authorize.assert_called_with("owner", operation="recording")
    db.v2_get_session_by_id = lambda _: {**TAKE, "deleted_at": "today"}
    assert upload()[0] == 404
    assert hear.call_count == 2


def test_a_negative_writer_verdict_never_reaches_the_speaker(chat, monkeypatch):
    from config import Config
    from types import SimpleNamespace
    db, _ = chat
    rejected = "That sounded worse."
    monkeypatch.setattr(ladder, "_write_support", lambda _db, choice, support: {support: rejected})
    opened = _whole(chat, monkeypatch)
    assert rejected not in json.dumps(opened)
    monkeypatch.setattr(Config, "MISTRAL_API_KEY", "unused")
    monkeypatch.setattr(ladder, "_authorized_line", lambda *_: SimpleNamespace(text=rejected))
    reply = practice_chat.try_line(db, "u1", TAKE["id"], "m1", turn=opened["turn"], retry="safe",
        heard="growth came slowly", words=WORDS[2:5], pcm=np.zeros(96000), duration_ms=6000)
    assert reply["line"] == "You landed the word."

"""
STORY: The founder labels a real trembling moment, and the answer stays with the Take.
OUTCOME: Confirm keeps one row and the next read is that answer. No keeps a no.
    Skip keeps nothing. The page never receives a measure or a suggestion.
    Erasing a Take reaches the labels. A changed answer is a new row.
    A labeled moment stays after the speaker's baseline changes.
PROVES: test_confirm_keeps_one_row, test_no_keeps_a_no_row, test_skip_keeps_nothing,
    test_a_changed_answer_is_a_new_row_and_the_newest_wins,
    test_the_review_payload_carries_no_measure_and_no_suggestion,
    test_labels_and_moments_survive_a_baseline_change,
    test_erasing_a_take_reaches_its_labels.
"""
import json

import pytest

from services import ai_page
from services.data_purge import (
    _AI_PAGE_LABEL_SEALS, _CAUSE_PICK_SEALS, _LADDER_RELATIONS, _LADDER_SEALS,
    _REAL_TAKE_REVIEW_CONTRACTS, _SPEAKER_NORMAL_RELATIONS, _SPEAKER_NORMAL_SEALS,
    legacy_additions,
)
from services.data_purge_project_scope import project_placement_sha256
from services.data_purge_registry import dependency_by_code, dependency_manifest_sha256
from services.refusal import Refusal

MOMENT = {"id": "m1", "start_ms": 41000, "end_ms": 55000, "rules": "vv-picker-1"}
SESSION = {
    "id": "11111111-1111-1111-1111-111111111111",
    "user_id": "user", "recording_id": "rec", "principal": "prin",
    "source": "audit_upload", "analysis_state": "ready", "take_index": 4,
    "created_at": "2026-12-10T00:00:00+00:00",
}


class _Result:
    def __init__(self, data):
        self.data = data


class _Store:
    def __init__(self):
        self.rows = []
        self.moments = []
        self.client = self

    def table(self, name):
        if name == ai_page.TABLE:
            return _Query(self, self.rows, "label")
        if name == ai_page.MOMENTS:
            return _Query(self, self.moments, "moment")
        raise AssertionError(name)


class _Query:
    def __init__(self, store, rows, kind):
        self.store = store
        self.kind = kind
        self.rows = list(rows)
        self.pending = None

    def insert(self, payload):
        self.pending = dict(payload)
        return self

    def upsert(self, payload, *, on_conflict, ignore_duplicates):
        assert on_conflict == "take_id,moment_id,rules_version"
        assert ignore_duplicates is True
        self.pending = payload
        return self

    def select(self, *_fields):
        return self

    def eq(self, key, value):
        self.rows = [row for row in self.rows if row.get(key) == value]
        return self

    def execute(self):
        target = self.store.rows if self.kind == "label" else self.store.moments
        if self.pending is None:
            return _Result(self.rows)
        batch = self.pending if isinstance(self.pending, list) else [self.pending]
        kept = []
        for item in batch:
            row = dict(item)
            if self.kind == "label":
                row["labeled_at"] = f"{len(target):08d}"
                row["id"] = f"row-{len(target)}"
                target.append(row)
            else:
                key = (row["take_id"], row["moment_id"], row["rules_version"])
                if any((have["take_id"], have["moment_id"], have["rules_version"]) == key
                       for have in target):
                    continue
                row["computed_at"] = "kept"
                target.append(row)
            kept.append(row)
        return _Result(kept)


def _page(monkeypatch, store=None):
    monkeypatch.setattr(ai_page, "_visible", lambda *_args: dict(SESSION))
    monkeypatch.setattr(ai_page, "_moments", lambda *_args: [dict(MOMENT)])
    return store or _Store()


def _yes(cause="searching", start=42000, end=50000):
    return {
        "moment_id": "m1", "trembling": "yes", "cause": cause,
        "fragment_start_ms": start, "fragment_end_ms": end,
    }


def test_cant_tell_is_kept_as_that_cause(monkeypatch):
    store = _page(monkeypatch)
    assert ai_page.save_label(store, "founder", SESSION["id"], _yes("can't tell")) == {"saved": True}
    assert store.rows[0]["cause"] == "can't tell"


def test_confirm_keeps_one_row(monkeypatch):
    store = _page(monkeypatch)
    assert ai_page.save_label(store, "founder", SESSION["id"], _yes("breath/pause")) == {"saved": True}
    assert len(store.rows) == 1
    row = store.rows[0]
    assert row["trembling"] == "yes"
    assert row["cause"] == "breath_and_pause"
    assert row["blind"] is True
    assert row["rules_version"] == "vv-picker-1"
    assert row["fragment_start_ms"] == 42000
    assert row["take_id"] == SESSION["id"]


def test_no_keeps_a_no_row(monkeypatch):
    store = _page(monkeypatch)
    ai_page.save_label(store, "founder", SESSION["id"], {"moment_id": "m1", "trembling": "no"})
    assert store.rows[0]["trembling"] == "no"
    assert store.rows[0]["cause"] is None
    assert store.rows[0]["fragment_start_ms"] is None


def test_skip_keeps_nothing(monkeypatch):
    store = _page(monkeypatch)
    with pytest.raises(Refusal):
        ai_page.save_label(store, "founder", SESSION["id"], {"moment_id": "m1", "trembling": "skip"})
    assert store.rows == []


def test_a_changed_answer_is_a_new_row_and_the_newest_wins(monkeypatch):
    store = _page(monkeypatch)
    monkeypatch.setattr(ai_page, "_playback", lambda *_args: (None, 134000))
    ai_page.save_label(store, "founder", SESSION["id"], _yes("searching"))
    ai_page.save_label(store, "founder", SESSION["id"], _yes("hard word"))
    assert len(store.rows) == 2
    opened = ai_page.open_recording(store, SESSION["id"])
    assert opened["moments"][0]["cause"] == "hard_word"
    assert opened["moments"][0]["trembling"] == "yes"


def test_a_fragment_inside_the_gap_keeps_nothing(monkeypatch):
    store = _page(monkeypatch)
    with pytest.raises(Refusal):
        ai_page.save_label(store, "founder", SESSION["id"], _yes(start=42000, end=42100))
    assert store.rows == []


def test_the_review_payload_carries_no_measure_and_no_suggestion(monkeypatch):
    snippet = {
        "id": "m1", "user_id": "user", "recording_id": "rec", "session_id": SESSION["id"],
        "start_offset_ms": 41000, "duration_ms": 14000,
        "metrics": {"vv": {"vocal": {"articulation_rate_wpm": 180}}},
    }

    class Database(_Store):
        def get_snippets_by_session(self, *_args, **_kwargs):
            return [snippet]

        def v2_get_session_by_id(self, _recording_id):
            return dict(SESSION)

    monkeypatch.setattr(ai_page.moment_picker_vv, "for_recording", lambda *_args, **_kwargs: {
        "rules": "vv-picker-1",
        "suggestions": {"m1": {"pattern": "rushing", "score": 0.91, "cues": ["pace"]}},
        "baseline": True, "normalisation": "recording", "errors": {"rushing": 1},
    })
    monkeypatch.setattr(ai_page, "_visible", lambda *_args: dict(SESSION))
    monkeypatch.setattr(ai_page, "_playback", lambda *_args: ("https://audio.example/take.m4a", 134000))
    monkeypatch.setattr(ai_page.acted_examples, "listing", lambda *_args: {"recordings": [{"score": 1}]})
    monkeypatch.setattr(ai_page.vv_baseline, "load", lambda *_args: {"score": 3, "suggestion": "hidden"})
    payload = ai_page.open_recording(Database(), SESSION["id"])
    text = json.dumps(payload)
    for word in ("suggestion", "score", "pattern", "cue", "deviation", "rewrite", "measure"):
        assert word not in text
    assert payload["moments"] == [{
        "id": "m1", "start_ms": 41000, "end_ms": 55000, "rules": "vv-picker-1",
        "trembling": None, "cause": None,
    }]


def test_labels_and_moments_survive_a_baseline_change(monkeypatch):
    snippets = [
        {"id": "m1", "start_offset_ms": 41000, "duration_ms": 14000,
         "metrics": {"vv": {"vocal": {}}}},
        {"id": "m2", "start_offset_ms": 70000, "duration_ms": 8000,
         "metrics": {"vv": {"vocal": {}}}},
    ]
    baseline = {"version": 1}
    calls = {"n": 0}

    def pick(_suites, _examples, loaded):
        calls["n"] += 1
        chosen = "m1" if loaded["version"] == 1 else "m2"
        return {
            "rules": "vv-picker-1",
            "suggestions": {chosen: {"pattern": "rushing", "score": 0.8, "cues": ["pace"]}},
        }

    class Database(_Store):
        def get_snippets_by_session(self, *_args, **_kwargs):
            return snippets

    monkeypatch.setattr(ai_page.moment_picker_vv, "for_recording", pick)
    monkeypatch.setattr(ai_page, "_visible", lambda *_args: dict(SESSION))
    monkeypatch.setattr(ai_page, "_playback", lambda *_args: (None, 134000))
    monkeypatch.setattr(ai_page.acted_examples, "listing", lambda *_args: {"recordings": []})
    monkeypatch.setattr(ai_page.vv_baseline, "load", lambda *_args: dict(baseline))
    database = Database()
    monkeypatch.setattr(ai_page, "_ready_takes", lambda _database: [
        ai_page._counted(database, dict(SESSION), "internal", "Take 4")])
    monkeypatch.setattr(ai_page, "_ready_uploads", lambda _database: [])

    listed = ai_page.recordings(database)
    assert listed["recordings"][0]["moments"] == 0
    assert calls["n"] == 0

    opened = ai_page.open_recording(database, SESSION["id"])
    assert calls["n"] == 1
    assert opened["moments"][0]["id"] == "m1"
    assert opened["moments"][0]["start_ms"] == 41000
    ai_page.save_label(database, "founder", SESSION["id"], _yes("breath/pause"))

    baseline["version"] = 2
    again = ai_page.open_recording(database, SESSION["id"])
    page = ai_page.recordings(database)
    assert calls["n"] == 1
    assert [moment["id"] for moment in again["moments"]] == ["m1"]
    assert again["moments"][0]["cause"] == "breath_and_pause"
    assert again["moments"][0]["start_ms"] == 41000
    assert page["recordings"][0]["moments"] == 1
    assert page["recordings"][0]["labeled"] == 1
    assert [row["moment_id"] for row in database.moments] == ["m1"]
    assert database.moments[0]["recording_id"] == "rec"
    with pytest.raises(Refusal):
        ai_page.save_label(database, "founder", SESSION["id"], {
            "moment_id": "m2", "trembling": "yes", "cause": "searching",
            "fragment_start_ms": 71000, "fragment_end_ms": 76000,
        })
    assert len(database.rows) == 1
    assert calls["n"] == 1


def test_a_take_without_the_training_yes_stays_off_the_page(monkeypatch):
    class _Chain:
        def order(self, *_args, **_kwargs):
            return self

        def limit(self, *_args):
            return self

        def execute(self):
            return _Result([dict(SESSION)])

    monkeypatch.setattr(ai_page, "_take_query", lambda _database: _Chain())
    monkeypatch.setattr(ai_page, "_eligible", lambda _database, rows: rows)
    monkeypatch.setattr(ai_page, "take_holds_training_yes", lambda *_args: False)
    monkeypatch.setattr(ai_page, "_ready_uploads", lambda _database: [])
    assert ai_page.recordings(object())["recordings"] == []


def test_a_processing_upload_stays_off_the_page(monkeypatch):
    class Takes:
        def list_training_import_sessions(self, **_kwargs):
            return [
                {"id": "22222222-2222-2222-2222-222222222222", "analysis_state": "ready",
                 "created_at": "2", "intake_context": {"topic": "board.m4a", "duration_sec": 3}},
                {"id": "33333333-3333-3333-3333-333333333333", "analysis_state": "processing",
                 "created_at": "3", "intake_context": {"topic": "later.m4a"}},
            ]

    monkeypatch.setattr(ai_page, "_ready_takes", lambda _database: [])
    monkeypatch.setattr(ai_page, "_moments", lambda *_args: [])
    monkeypatch.setattr(ai_page, "_latest", lambda *_args: {})
    page = ai_page.recordings(type("Database", (), {"takes": Takes()})())
    assert [row["title"] for row in page["recordings"]] == ["board.m4a"]
    assert page["recordings"][0]["source"] == "external"


def test_upload_uses_the_profile_language_and_stops_without_one(monkeypatch):
    seen = {}

    def start(_database, _audio, _form, *, uploader_id, topic, language):
        seen.update(uploader=uploader_id, topic=topic, language=language)
        return {"session_id": "s"}, 202

    monkeypatch.setattr(ai_page, "start_training_import", start)
    audio = type("Audio", (), {"filename": "board.m4a"})()

    class Database:
        def get_user_proficient_languages(self, _founder):
            return ["pl", "en"]

    payload, status = ai_page.begin_upload(Database(), "founder", audio, {})
    assert (status, payload["session_id"], seen["language"], seen["topic"]) == (202, "s", "pl", "board.m4a")

    class Empty:
        def get_user_proficient_languages(self, _founder):
            return None

    with pytest.raises(Refusal) as caught:
        ai_page.begin_upload(Empty(), "founder", audio, {})
    assert caught.value.status == 400
    assert seen["language"] == "pl"


def test_erasing_a_take_reaches_its_labels():
    item = dependency_by_code("ai_page_labels_by_take")
    moments = dependency_by_code("ai_page_moments_by_take")
    picks = dependency_by_code("ai_page_cause_picks_by_take")
    ladder = dependency_by_code("tremble_ladder_rows_by_take")
    drafts = dependency_by_code("tremble_drafts_by_take")
    accepts = dependency_by_code("tremble_writer_accepts_by_take")
    assert item is not None and moments is not None and picks is not None
    assert ladder is not None and drafts is not None and accepts is not None
    assert (item.relation, item.selector_column, item.locator_kind, item.disposition) == (
        "ai_page_labels", "take_id", "take", "delete")
    assert (moments.relation, moments.selector_column, moments.locator_kind, moments.disposition) == (
        "ai_page_moments", "take_id", "take", "delete")
    assert (picks.relation, picks.selector_column, picks.locator_kind, picks.disposition) == (
        "ai_page_cause_picks", "take_id", "take", "delete")


def test_a_seal_from_before_the_labels_can_finish():
    assert dependency_manifest_sha256() == _REAL_TAKE_REVIEW_CONTRACTS["account"][1]
    assert project_placement_sha256() == _REAL_TAKE_REVIEW_CONTRACTS["project"][1]
    current = _REAL_TAKE_REVIEW_CONTRACTS["account"][1]
    brought = (*_SPEAKER_NORMAL_RELATIONS, "ai_page_cause_picks", *_LADDER_RELATIONS)
    assert legacy_additions("account", _REAL_TAKE_REVIEW_CONTRACTS["account"][0], current) == (
        "ai_page_moments", "ai_page_labels", "real_take_reviews", *brought)
    assert legacy_additions("account", _AI_PAGE_LABEL_SEALS["account"], current) == (
        "ai_page_moments", "ai_page_labels", *brought)
    assert legacy_additions("account", _SPEAKER_NORMAL_SEALS["account"], current) == brought
    assert legacy_additions("account", _CAUSE_PICK_SEALS["account"], current) == (
        "ai_page_cause_picks", *_LADDER_RELATIONS)
    assert legacy_additions("account", _LADDER_SEALS["account"], current) == _LADDER_RELATIONS
    project = _REAL_TAKE_REVIEW_CONTRACTS["project"][1]
    assert legacy_additions("project", _SPEAKER_NORMAL_SEALS["project"], project) == brought
    assert legacy_additions("project", _CAUSE_PICK_SEALS["project"], project) == (
        "ai_page_cause_picks", *_LADDER_RELATIONS)
    assert legacy_additions("project", _LADDER_SEALS["project"], project) == _LADDER_RELATIONS
    assert legacy_additions("account", "other", current) is None

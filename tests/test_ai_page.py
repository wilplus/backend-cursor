"""
STORY: The founder labels a real trembling moment, and the answer stays with the Take.
OUTCOME: Confirm keeps one row and the next read is that answer. No keeps a no.
    Skip excludes the moment without a Yes or No label. The page never receives a measure or a suggestion.
    Erasing a Take reaches the labels. A changed answer is a new row.
    A labeled moment stays after the speaker's baseline changes.
    Three measured parts open shakiest first, with no score, pattern or cause.
    A finished Take is counted before anyone opens it.
    The list counts every recording in one read.
    A private comparison pairs an eligible blind correction only with an earlier prediction.
PROVES: test_review_saves_all_confirmed_causes_together,
    test_confirm_keeps_one_row, test_no_keeps_a_no_row, test_skip_excludes_without_a_training_label,
    test_a_changed_answer_is_a_new_row_and_the_newest_wins,
    test_the_review_payload_carries_no_measure_and_no_suggestion,
    test_labels_and_moments_survive_a_baseline_change,
    test_three_measured_parts_open_shakiest_first,
    test_a_finished_take_is_counted_before_it_is_opened,
    test_a_recording_with_no_windows_is_one_moment,
    test_a_miss_while_keeping_moments_does_not_stop_the_take,
    test_the_list_counts_every_recording_in_one_read,
    test_private_evaluation_uses_the_latest_blind_label_and_original_guess,
    test_erasing_a_take_reaches_its_labels.
"""
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from tests.fakes import FakeResult, FakeSupabaseClient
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
        if name == ai_page.REVIEWS:
            return _Query(self, self.rows, "current")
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

    def order(self, _key):
        return self

    def range(self, start, end):
        self.rows = self.rows[start:end + 1]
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


def test_review_saves_all_confirmed_causes_together(monkeypatch):
    store = _page(monkeypatch)
    first = {"id": "early", "start_ms": 42000, "end_ms": 44000, "cause": "searching"}
    last = {"id": "late", "start_ms": 43000, "end_ms": 47000, "cause": "hard_word"}
    def save(parts):
        return ai_page.save_label(store, "founder", SESSION["id"], {
            "moment_id": "m1", "trembling": "yes", "fragments": parts})
    for invalid in [[], [first, first], [first, {**last, "end_ms": 56000}], [first, {**last, "cause": "other"}]]:
        with pytest.raises(Refusal):
            save(invalid)
    assert not store.rows
    assert save([{**last, "draft": "private"}, first]) == {"saved": True}
    assert len(store.rows) == 1
    current = ai_page._latest(store, SESSION["id"])["m1"]
    assert ai_page._public_moment(MOMENT, current)["fragments"] == [first, last]
    excluded = ai_page.Exclusions({"other": {"trembling": "skip", "start_ms": 44000, "end_ms": 46000}})
    assert list(ai_page.training_parts(current, excluded)) == [first]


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


def test_private_evaluation_uses_the_latest_blind_label_and_original_guess(monkeypatch):
    from services import cause_picker_vv as picker

    store = _page(monkeypatch)
    take_id = SESSION["id"]
    ai_page.save_label(store, "founder", take_id, _yes("searching"))
    ai_page.save_label(store, "founder", take_id, _yes("hard word", 43000, 44000))
    store.rows[0]["labeled_at"] = "2026-12-10T12:00:00Z"
    store.rows[1]["labeled_at"] = "2026-12-10T12:10:00Z"
    original = {"take_id": take_id, "moment_id": "m1", "spot": "tremble",
                "rules_version": picker.RULES_VERSION, "suggestion_shown": False,
                "computed_at": "2026-12-10T11:00:00Z", "suggestion": "searching"}
    store.list_ai_page_cause_picks = lambda _id: [
        original, {**original, "spot": "steady"}, {**original, "rules_version": picker.PREVIOUS_VERSION},
    ]
    assert picker.reviewed_examples(store, take_id) == [{
        "take_id": take_id, "moment_id": "m1", "rules_version": picker.RULES_VERSION,
        "suggestion": "searching", "cause": "hard_word", "fragment_start_ms": 43000, "fragment_end_ms": 44000,
    }]
    assert picker.hard_word_validation(store, [take_id, take_id]) == {
        "reviewed": 1, "misses": 1, "hits": 0, "false_alarms": 0, "abstained": 0}
    original.update(suggestion=None, measures={"hard_word": {"selected": True}})
    assert picker.hard_word_validation(store, [take_id])["hits"] == 1
    store.rows[-1]["cause"] = "breath_and_pause"
    assert picker.hard_word_validation(store, [take_id])["false_alarms"] == 1
    for edit in ({"cause": "can't tell"}, {"trembling": "no"}, {"blind": False}):
        with monkeypatch.context() as change:
            for key, value in edit.items():
                change.setitem(store.rows[-1], key, value)
            assert picker.reviewed_examples(store, take_id) == []
    with monkeypatch.context() as change:
        change.setattr(ai_page, "_latest", lambda *_: {"m1": {"trembling": "skip"}})
        assert picker.reviewed_examples(store, take_id) == []
    original["suggestion_shown"] = True
    assert picker.reviewed_examples(store, take_id) == []
    original.update(suggestion_shown=False, computed_at="2026-12-10T12:05:00Z")
    assert picker.reviewed_examples(store, take_id) == []
    original["computed_at"] = "2026-12-10T11:00:00Z"
    monkeypatch.setattr(ai_page, "_visible", lambda *_a: {"source": "training_import"})
    assert picker.reviewed_examples(store, take_id) == []
    monkeypatch.setattr(ai_page, "_visible", lambda *_a: None)
    assert picker.reviewed_examples(store, take_id) == []


def test_no_keeps_a_no_row(monkeypatch):
    store = _page(monkeypatch)
    ai_page.save_label(store, "founder", SESSION["id"], {"moment_id": "m1", "trembling": "no"})
    assert store.rows[0]["trembling"] == "no"
    assert store.rows[0]["cause"] is None
    assert store.rows[0]["fragment_start_ms"] is None


def test_skip_excludes_without_a_training_label(monkeypatch):
    row = {"moment_id": "m1", "start_ms": 41000, "end_ms": 55000, "rules_version": "vv-picker-1"}
    client = FakeSupabaseClient({ai_page.MOMENTS: [row], ai_page.REVIEWS: [{"moment_id": "m1", "trembling": "skip"}]})
    db = SimpleNamespace(client=client)
    monkeypatch.setattr(ai_page, "_visible", lambda *_args: dict(SESSION))
    monkeypatch.setattr(ai_page, "_playback", lambda *_args: (None, 134000))
    monkeypatch.setattr(ai_page.cause_picker_vv, "stored_moment_ids", lambda *_args: {"m1"})
    skip = {"moment_id": "m1", "trembling": "skip"}
    assert ai_page.save_label(db, "founder", SESSION["id"], skip) == {"saved": True}
    assert client.tables[ai_page.MOMENTS].payload == {"skipped_at": "now"}
    assert ai_page.TABLE not in client.tables
    [moment] = ai_page.open_recording(db, SESSION["id"])["moments"]
    assert moment["trembling"] == "skip" and moment["cause"] is None
    with pytest.raises(Refusal):
        ai_page.save_label(db, "founder", SESSION["id"], {**skip, "cause": "searching"})


def test_skipped_moment_beats_unfinished_drafts_and_stale_fragment_edits(monkeypatch):
    store = _page(monkeypatch)
    saved = {"m1": {"trembling": "skip", "id": "skipped"}}
    state = dict(MOMENT, skipped_at="now", cause_checkpoint={"base": "skipped", "state": {"current": "a"}})
    monkeypatch.setattr(ai_page, "_moments", lambda *_: [state])
    monkeypatch.setattr(ai_page, "_latest", lambda *_: saved)
    monkeypatch.setattr(ai_page, "_playback", lambda *_: ("listen", 134000))
    current = ai_page.open_recording(store, SESSION["id"])
    assert current["playback"]["url"] == "listen"
    [moment] = current["moments"]
    assert moment["trembling"] == "skip"
    assert not {"checkpoint", "review", "fragments", "first_answer"}.intersection(moment)
    stale = dict(moment_id="m1", trembling="yes", fragments=[
        dict(id="a", start_ms=41000, end_ms=42100, comment="Old note", cause="searching")])
    with pytest.raises(Refusal) as conflict:
        ai_page.save_label(store, "founder", SESSION["id"], stale)
    assert conflict.value.status == 409
    assert not store.rows


def test_a_changed_answer_is_a_new_row_and_the_newest_wins(monkeypatch):
    store = _page(monkeypatch)
    monkeypatch.setattr(ai_page, "_playback", lambda *_args: (None, 134000))
    ai_page.save_label(store, "founder", SESSION["id"], _yes("searching"))
    ai_page.save_label(store, "founder", SESSION["id"], _yes("hard word"))
    assert len(store.rows) == 2
    opened = ai_page.open_recording(store, SESSION["id"])
    assert opened["moments"][0]["cause"] == "hard_word"
    assert opened["moments"][0]["trembling"] == "yes"


def test_fragment_comments_survive_edits_in_playback_order(monkeypatch):
    store = _page(monkeypatch)
    first = {"id": "early", "start_ms": 41100, "end_ms": 42000,
             "cause": "hard_word", "comment": "Slow down."}
    last = {"id": "late", "start_ms": 45000, "end_ms": 46000,
            "cause": "searching", "comment": "Finish the phrase."}
    review = {"moment_id": "m1", "trembling": "yes", "fragments": [last, first]}
    save = ai_page.save_label(store, "founder", SESSION["id"], review)
    assert save == {"saved": True, "fragments": [first, last]}
    assert len(store.rows) == 1
    assert store.rows[0]["cause"] == "hard_word"
    assert ai_page.open_recording(store, SESSION["id"])["moments"][0]["fragments"] == [first, last]
    edit = dict(last, comment="Try it again.")
    ai_page.save_label(store, "founder", SESSION["id"], dict(review, fragments=[edit]))
    assert ai_page.open_recording(store, SESSION["id"])["moments"][0]["fragments"] == [edit]
    assert store.rows[0]["fragments"] == [first, last]
    ai_page.save_label(store, "founder", SESSION["id"], {"moment_id": "m1", "trembling": "no"})
    assert "fragments" not in ai_page.open_recording(store, SESSION["id"])["moments"][0]


@pytest.mark.parametrize("bad", [{"start_ms": 0}, {"end_ms": 56000}, {"end_ms": 43199},
                                 {"id": "a"}, {"start_ms": 43000.5}, {"cause": "other"},
                                 {"comment": "  "}, {"comment": "x" * 321}])
def test_bad_second_fragment_rejects_the_whole_answer(monkeypatch, bad):
    store = _page(monkeypatch)
    first = {"id": "a", "start_ms": 41000, "end_ms": 42000,
             "cause": "searching", "comment": "Pause."}
    second = dict(first, id="b", start_ms=43000, end_ms=44000)
    with pytest.raises(Refusal):
        ai_page.save_label(store, "founder", SESSION["id"], {
            "moment_id": "m1", "trembling": "yes", "fragments": [first, {**second, **bad}],
        })
    assert not store.rows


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

    monkeypatch.setattr(ai_page, "_visible", lambda *_args: dict(SESSION))
    monkeypatch.setattr(ai_page, "_playback", lambda *_args: ("https://audio.example/take.m4a", 134000))
    monkeypatch.setattr(ai_page.acted_examples, "listing", lambda *_args: {"recordings": []})
    monkeypatch.setattr(ai_page.vv_baseline, "load", lambda *_args: None)
    payload = ai_page.open_recording(Database(), SESSION["id"])
    text = json.dumps(payload)
    for word in ("suggestion", "score", "pattern", "cue", "deviation", "rewrite", "measure"):
        assert word not in text
    assert payload["moments"] == [{
        "id": "m1", "start_ms": 41000, "end_ms": 55000, "rules": "vv-picker-2",
        "trembling": None, "cause": None,
    }]


def test_labels_and_moments_survive_a_baseline_change(monkeypatch):
    snippets = [
        {"id": "m1", "start_offset_ms": 41000, "duration_ms": 14000,
         "metrics": {"vv": {"vocal": {"speech_rate_wpm": 120}}}},
        {"id": "m2", "start_offset_ms": 70000, "duration_ms": 8000,
         "metrics": {"vv": {"vocal": {"speech_rate_wpm": 200}}}},
    ]
    calls = {"n": 0}

    def load(*_args):
        calls["n"] += 1
        return {"speech_seconds": 60, "cues": {
            "speech_rate_wpm": {"mean": 120, "sd": 25},
            "articulation_rate_wpm": {"mean": 140, "sd": 25},
            "pause_share": {"mean": 0.1, "sd": 0.08},
        }}

    class Database(_Store):
        def get_snippets_by_session(self, *_args, **_kwargs):
            return snippets

    monkeypatch.setattr(ai_page, "_visible", lambda *_args: dict(SESSION))
    monkeypatch.setattr(ai_page, "_playback", lambda *_args: (None, 134000))
    monkeypatch.setattr(ai_page.acted_examples, "listing", lambda *_args: {"recordings": []})
    monkeypatch.setattr(ai_page.vv_baseline, "load", load)
    database = Database()
    monkeypatch.setattr(ai_page, "_ready_takes", lambda _database: [
        ai_page._counted(database, dict(SESSION), "internal", "Take 4")])
    monkeypatch.setattr(ai_page, "_ready_uploads", lambda _database: [])

    listed = ai_page.recordings(database)
    assert listed["recordings"][0]["moments"] == 0
    assert calls["n"] == 0

    opened = ai_page.open_recording(database, SESSION["id"])
    assert calls["n"] == 1
    assert [moment["id"] for moment in opened["moments"]] == ["m2", "m1"]
    ai_page.save_label(database, "founder", SESSION["id"], _yes("breath/pause"))

    again = ai_page.open_recording(database, SESSION["id"])
    page = ai_page.recordings(database)
    assert calls["n"] == 1
    assert [moment["id"] for moment in again["moments"]] == ["m2", "m1"]
    assert again["moments"][1]["cause"] == "breath_and_pause"
    assert page["recordings"][0]["moments"] == 2
    assert page["recordings"][0]["labeled"] == 1
    assert [row["moment_id"] for row in database.moments] == ["m2", "m1"]
    assert database.moments[0]["recording_id"] == "rec"
    with pytest.raises(Refusal):
        ai_page.save_label(database, "founder", SESSION["id"], {
            "moment_id": "missing", "trembling": "yes", "cause": "searching",
            "fragment_start_ms": 71000, "fragment_end_ms": 76000,
        })
    assert len(database.rows) == 1
    assert calls["n"] == 1


def test_the_list_counts_every_recording_in_one_read(monkeypatch):
    takes = []
    for index in range(3):
        takes.append({
            **SESSION, "id": f"id-{index}", "principal": "prin",
            "created_at": f"2026-12-1{index}T00:00:00+00:00",
            "intake_context": {"duration_sec": 4},
        })
    calls = []
    yes = {"n": 0}

    moments = [
        {"take_id": "id-0", "moment_id": "a", "end_ms": 1000},
        {"take_id": "id-1", "moment_id": "b", "end_ms": 2000},
        {"take_id": "id-2", "moment_id": "c", "end_ms": 3000},
        {"take_id": "id-2", "moment_id": "d", "end_ms": 4000},
    ]
    reviews = [{"take_id": "id-2", "moment_id": "c"}]

    def read(name, rows):
        def page(query):
            calls.append(name)
            start, end = next(args for op, args, _ in reversed(query.calls) if op == "range")
            return rows[start:end + 1]
        return page

    database = SimpleNamespace(client=FakeSupabaseClient({
        ai_page.MOMENTS: read(ai_page.MOMENTS, moments),
        ai_page.REVIEWS: read(ai_page.REVIEWS, reviews),
    }))

    def check(*_args):
        yes["n"] += 1
        return True

    monkeypatch.setattr(ai_page, "_eligible", lambda _database, _rows: takes)
    monkeypatch.setattr(ai_page, "take_holds_training_yes", check)
    monkeypatch.setattr(ai_page, "_ready_uploads", lambda _database: [])
    page = ai_page.recordings(database)
    assert sorted(calls) == sorted([ai_page.MOMENTS, ai_page.REVIEWS])
    assert yes["n"] == 1
    assert [(row["id"], row["moments"], row["labeled"], row["length_ms"]) for row in page["recordings"]] == [
        ("id-2", 2, 1, 4000),
        ("id-1", 1, 0, 4000),
        ("id-0", 1, 0, 4000),
    ]

    # More than one PostgREST page of answers must not hide another recording.
    extra = [{"take_id": "id-0", "moment_id": f"m{i}", "end_ms": 1000} for i in range(1001)]
    moments[:0] = extra
    reviews[:0] = extra
    rows = ai_page.recordings(database)["recordings"]
    assert [(row["id"], row["moments"], row["labeled"]) for row in rows] == [
        ("id-2", 2, 1), ("id-1", 1, 0), ("id-0", 1002, 1001),
    ]


def test_queue_batches_projects_but_rechecks_each_speakers_authority():
    arcs = [str(UUID(int=n + 1)) for n in range(50)]
    owners = ["other", "revoked", "never"] + ["owner"] * 47
    sessions = [
        {**SESSION, "id": str(i), "arc_id": arc, "owner_principal_id": owner,
         "user_id": owner, "recording_id": f"r{i}", "intake_context": {"duration_sec": 6}}
        for i, (arc, owner) in enumerate(zip(arcs, owners))
    ]
    grant = {"active": True, "grant_event_id": "grant", "granted_at": "2026-01-02T12:00:00Z"}
    checked = []
    grants = FakeResult([{"acquisition_principal_id": p} for p in ("owner", "revoked", "other")])

    def status(owner):
        checked.append(owner)
        return grant if owner in ("owner", "other") else {"active": False}

    client = FakeSupabaseClient({
        "v2_sessions": sessions,
        "projects": [{"id": arc, "owner_principal_id": "wrong" if i == 3 else owners[i],
                      "archived_at": i == 4, "tombstoned_at": i == 5} for i, arc in enumerate(arcs)],
        "project_deletion_requests": [
            {"project_id": arcs[6], "state": "pending"},
            {"project_id": arcs[8], "state": "confirmed"},
            {"project_id": arcs[9], "state": "done"},
            {"project_id": arcs[10], "state": "cancelled"},
        ],
        "owner_principals": [{"id": p, "user_id": p} for p in set(owners)],
        "ml_consent_events": lambda _: grants,
        "processing_recording_attempts": [
            {"recording_id": "r7", "acquisition_principal_id": "different"},
            {"recording_id": "r0", "acquisition_principal_id": "other"},
        ],
    }, rpc_rows={
        "resolve_phase1_acquisition_principal_v1": ["owner"],
        "get_phase1_processing_authorization_v1": [{"authorized": True, "pooled_learning_eligible": False}],
    })
    db = SimpleNamespace(client=client, get_mlc2_training_consent_status=status,
                         v2_get_session_by_id=lambda take_id: sessions[int(take_id)])
    expected = ["0", *map(str, range(10, 50))]
    assert [row["id"] for row in ai_page.recordings(db)["recordings"]] == expected
    assert "never" not in checked and "revoked" in checked
    for table in ("projects", "project_deletion_requests"):
        assert len([c for c in client.tables[table].calls if c[0] == "select"]) == 1
    assert len(client.rpcs["resolve_phase1_acquisition_principal_v1"].calls) == 1

    # Missing deletion information must never be treated as permission.
    with pytest.MonkeyPatch.context() as change:
        change.setattr(client.tables["project_deletion_requests"], "execute",
                       lambda: FakeResult([], count=1))
        assert ai_page.recordings(db)["recordings"] == []

    # A truncated grant read must never hide an eligible speaker.
    grants.data = grants.data[:1]
    assert [row["id"] for row in ai_page.recordings(db)["recordings"]] == expected
    assert "never" in checked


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

    def start(_database, _audio, _form, *, uploader_id, topic, language, admin_speaker, admin_session):
        seen.update(uploader=uploader_id, topic=topic, language=language)
        return {"session_id": "s"}, 202

    monkeypatch.setattr(ai_page, "start_training_import", start)
    audio = type("Audio", (), {"filename": "board.m4a"})()

    class Database:
        def get_user_proficient_languages(self, _founder):
            return ["pl", "en"]

    with pytest.raises(Refusal):
        ai_page.begin_upload(Database(), "founder", audio, {})
    assert not seen
    payload, status = ai_page.begin_upload(Database(), "founder", audio, {
        "speaker_name": "Sam", "idempotency_key": SESSION["id"]})
    assert (status, payload["session_id"], seen["language"], seen["topic"]) == (202, "s", "pl", "board.m4a")

    class Empty:
        def get_user_proficient_languages(self, _founder):
            return None

    with pytest.raises(Refusal) as caught:
        ai_page.begin_upload(Empty(), "founder", audio, {})
    assert caught.value.status == 400
    assert seen["language"] == "pl"


def _part(name, start, rate):
    return {
        "id": name, "start_offset_ms": start, "duration_ms": 4000,
        "metrics": {"vv": {"vocal": {
            "speech_rate_wpm": rate, "articulation_rate_wpm": rate, "pause_share": 0.1,
        }}},
    }


def _usual():
    return {"speech_seconds": 60, "cues": {
        "speech_rate_wpm": {"mean": 120, "sd": 25},
        "articulation_rate_wpm": {"mean": 120, "sd": 25},
        "pause_share": {"mean": 0.1, "sd": 0.08},
    }}


def test_three_measured_parts_open_shakiest_first(monkeypatch):
    snippets = [_part("calm", 0, 120), _part("mid", 5000, 170), _part("late", 20000, 220)]

    class Database(_Store):
        def get_snippets_by_session(self, *_args, **_kwargs):
            return snippets

    monkeypatch.setattr(ai_page, "_visible", lambda *_args: dict(SESSION))
    monkeypatch.setattr(ai_page, "_playback", lambda *_args: (None, 30000))
    monkeypatch.setattr(ai_page.acted_examples, "listing", lambda *_args: {"recordings": []})
    monkeypatch.setattr(ai_page.vv_baseline, "load", lambda *_args: _usual())
    payload = ai_page.open_recording(Database(), SESSION["id"])
    text = json.dumps(payload)
    for word in ("suggestion", "score", "pattern", "cue", "deviation"):
        assert word not in text
    assert [moment["id"] for moment in payload["moments"]] == ["late", "mid", "calm"]
    assert [moment["cause"] for moment in payload["moments"]] == [None, None, None]


def test_a_finished_take_is_counted_before_it_is_opened(monkeypatch):
    snippets = [_part("a", 0, 120), _part("b", 5000, 150), _part("c", 10000, 180)]

    class Database(_Store):
        def get_snippets_by_session(self, *_args, **_kwargs):
            return snippets

    monkeypatch.setattr(ai_page.acted_examples, "listing", lambda *_args: {"recordings": []})
    monkeypatch.setattr(ai_page.vv_baseline, "load", lambda *_args: None)
    database = Database()
    ai_page.remember_moments(database, dict(SESSION))
    calls = {"n": 0}
    real = ai_page._pick

    def counting(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(ai_page, "_pick", counting)
    monkeypatch.setattr(ai_page, "_ready_takes", lambda _database: [
        ai_page._counted(database, dict(SESSION), "internal", "Take 1")])
    monkeypatch.setattr(ai_page, "_ready_uploads", lambda _database: [])
    listed = ai_page.recordings(database)
    assert listed["recordings"][0]["moments"] == 3
    assert listed["recordings"][0]["labeled"] == 0
    assert calls["n"] == 0


@pytest.mark.parametrize(("duration", "expected"), [(6.5, 6500), (None, 4500)])
def test_open_reuses_playback_metadata_and_preserves_blind_labels(duration, expected):
    reads = []
    session = {**SESSION, "source": "training_import"}
    picker = ai_page.cause_picker_vv
    client = FakeSupabaseClient({
        ai_page.MOMENTS: [{"moment_id": "m", "start_ms": 2000, "end_ms": 4500}],
        ai_page.REVIEWS: [{"moment_id": "m", "trembling": "no", "labeled_at": "2"}],
        picker.TABLE: [{"moment_id": "m", "spot": "tremble", "rules_version": picker.RULES_VERSION,
                        "suggestion": "searching"}],
    })

    def recording(recording_id, *, user_id):
        reads.append((recording_id, user_id))
        return {"audio_url": "https://audio.example/take.mp3", "duration": duration}

    db = SimpleNamespace(client=client, v2_get_session_by_id=lambda _: session, get_recording=recording)
    opened = ai_page.open_recording(db, session["id"])
    assert reads == [(session["recording_id"], session["user_id"])]
    assert opened["playback"] == {"url": "https://audio.example/take.mp3", "duration_ms": expected}
    assert opened["moments"] == [{"id": "m", "start_ms": 2000, "end_ms": 4500,
                                  "rules": ai_page.RULES, "trembling": "no", "cause": None}]
    assert not any(c[0] == "upsert" for c in client.tables[picker.TABLE].calls)

    session["intake_context"] = {"archived_at": "2026-12-12"}
    with pytest.raises(Refusal):
        ai_page.open_recording(db, session["id"])
    assert len(reads) == 1


def test_a_recording_with_no_windows_is_one_moment(monkeypatch):
    class Database(_Store):
        def get_snippets_by_session(self, *_args, **_kwargs):
            return [{"id": "loose", "metrics": {"vv": {"vocal": {}}}}]

    session = {**SESSION, "intake_context": {"duration_sec": 8}}
    monkeypatch.setattr(ai_page, "_visible", lambda *_args: dict(session))
    monkeypatch.setattr(ai_page, "_playback", lambda *_args: (None, 8000))
    monkeypatch.setattr(ai_page.acted_examples, "listing", lambda *_args: {"recordings": []})
    monkeypatch.setattr(ai_page.vv_baseline, "load", lambda *_args: None)
    payload = ai_page.open_recording(Database(), SESSION["id"])
    assert payload["moments"] == [{
        "id": "recording", "start_ms": 0, "end_ms": 8000, "rules": "vv-picker-2",
        "trembling": None, "cause": None,
    }]


def test_a_miss_while_keeping_moments_does_not_stop_the_take():
    class Broken:
        def table(self, _name):
            raise RuntimeError("down")

    ai_page.remember_moments(Broken(), {"id": "take"})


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
    brought = (*_SPEAKER_NORMAL_RELATIONS, "ai_page_cause_picks", *_LADDER_RELATIONS, "tutor_students", "tutors")
    assert legacy_additions("account", _REAL_TAKE_REVIEW_CONTRACTS["account"][0], current) == (
        "ai_page_moments", "ai_page_labels", "real_take_reviews", *brought)
    assert legacy_additions("account", _AI_PAGE_LABEL_SEALS["account"], current) == (
        "ai_page_moments", "ai_page_labels", *brought)
    assert legacy_additions("account", _SPEAKER_NORMAL_SEALS["account"], current) == brought
    assert legacy_additions("account", _CAUSE_PICK_SEALS["account"], current) == (
        "ai_page_cause_picks", *_LADDER_RELATIONS, "tutor_students", "tutors")
    assert legacy_additions("account", _LADDER_SEALS["account"], current) == (
        *_LADDER_RELATIONS, "tutor_students", "tutors")
    project = _REAL_TAKE_REVIEW_CONTRACTS["project"][1]
    assert legacy_additions("project", _SPEAKER_NORMAL_SEALS["project"], project) == brought
    assert legacy_additions("project", _CAUSE_PICK_SEALS["project"], project) == (
        "ai_page_cause_picks", *_LADDER_RELATIONS, "tutor_students", "tutors")
    assert legacy_additions("project", _LADDER_SEALS["project"], project) == (
        *_LADDER_RELATIONS, "tutor_students", "tutors")
    assert legacy_additions("account", "other", current) is None


def test_assisted_review_keeps_the_first_answer_and_separate_decisions(monkeypatch):
    store = _page(monkeypatch)
    first = {"answer": "no", "prior_label": False, "reviewer": "founder",
             "version": "phrase-timing-v1", "ranges": [
                 {"id": f"p{i}", "start_ms": t, "end_ms": t + 800}
                 for i, t in enumerate([41000, 43000, 45000], 1)]}
    monkeypatch.setattr(ai_page, "_moments", lambda *_: [dict(MOMENT, first_review=first)])
    monkeypatch.setattr(ai_page, "_playback", lambda *_: (None, 134000))
    one = dict(id="a", start_ms=41000, end_ms=42100, comment="Pause.", draft="Pause.",
               cause="breath/pause", kind="coaching", intervention_id="common")
    two = dict(one, id="b", start_ms=43000, end_ms=43800)
    extra = dict(id="c", start_ms=47000, end_ms=48000, comment="", cause="can't tell", kind="skip")
    body = dict(moment_id="m1", trembling="yes", fragments=[extra, two, one],
                review={"choices": {"p1": "a", "p2": "b", "p3": "skip"}, "complete": True})
    result = ai_page.save_label(store, "founder", SESSION["id"], body)
    assert [x.get("intervention_id") for x in result["fragments"]] == ["common", "common", None]
    stored = store.rows[0]["fragment_review"]
    assert stored["initial"] == "no" and stored["added"] == ["c"]
    assert stored["complete"] is False
    assert not ai_page._label_history(store, SESSION["id"])[0]["blind"]
    assert not list(ai_page.training_parts(store.rows[0], ai_page.Exclusions({})))
    assert [x["result"] for x in stored["ranges"]] == ["adjusted", "accepted", "skip"]
    assert stored["ranges"][0]["end_ms"] == 41800
    reopened = ai_page.open_recording(store, SESSION["id"])["moments"][0]
    assert reopened["fragments"] == result["fragments"]
    assert reopened["review"]["choices"] == body["review"]["choices"]
    assert "first_review" not in reopened
    for bad in [dict(two, comment="Different."), dict(two, cause="searching"),
                dict(two, kind="rephrase"), dict(two, intervention_id="")]:
        with pytest.raises(Refusal):
            ai_page.save_label(store, "founder", SESSION["id"], {**body, "fragments": [one, bad]})
    with pytest.raises(Refusal):
        ai_page.save_label(store, "founder", SESSION["id"], dict(body, review={"choices": {"p1": "missing"}}))
    assert len(store.rows) == 1


def test_matching_final_interventions_group_on_save_and_keep_individual_drafts(monkeypatch):
    store = _page(monkeypatch)
    first = {"answer": "yes", "prior_label": False, "reviewer": "founder",
             "version": "phrase-timing-v1", "ranges": []}
    monkeypatch.setattr(ai_page, "_moments", lambda *_: [dict(MOMENT, first_review=first)])
    monkeypatch.setattr(ai_page, "_playback", lambda *_: (None, 134000))
    one = dict(id="a", start_ms=41000, end_ms=42100, comment="Pause.", draft="Draft A",
               cause="breath/pause", kind="coaching", intervention_id="primary")
    parts = [one, dict(one, id="b", start_ms=43000, end_ms=43800, intervention_id="other",
                       comment=" Pause. ", draft="Draft B"),
             dict(one, id="c", start_ms=44000, end_ms=44800, cause="searching", intervention_id="cause"),
             dict(one, id="d", start_ms=45000, end_ms=45800, kind="rephrase", intervention_id="type"),
             dict(one, id="e", start_ms=46000, end_ms=46800, comment="Pause here.", intervention_id="edit")]
    body = dict(moment_id="m1", trembling="yes", fragments=parts, review={"choices": {}, "complete": True})
    result = ai_page.save_label(store, "founder", SESSION["id"], body)
    saved = ai_page.open_recording(store, SESSION["id"])["moments"][0]["fragments"]
    assert saved == result["fragments"]
    assert [p["intervention_id"] for p in saved] == ["primary", "primary", "cause", "type", "edit"]
    assert [(p["id"], p["draft"], p["start_ms"]) for p in saved[:2]] == [
        ("a", "Draft A", 41000), ("b", "Draft B", 43000)]
    again = ai_page.save_label(store, "founder", SESSION["id"], dict(body, fragments=saved))
    assert again["fragments"] == saved


def test_timed_windows_are_hidden_until_the_first_listen_and_missing_timings_stay_manual(monkeypatch):
    store = _page(monkeypatch)
    monkeypatch.setattr(ai_page, "_playback", lambda *_: (None, 134000))
    words = [dict(text="again", start_ms=t, end_ms=t+900) for t in (41000, 45000, 53000)]
    monkeypatch.setattr(ai_page, "_timings", lambda *_: words)
    assert "ranges" not in json.dumps(ai_page.open_recording(store, SESSION["id"]))
    monkeypatch.setattr(_Query, "update", _Query.insert, raising=False)
    monkeypatch.setattr(_Query, "is_", lambda self, *_: self, raising=False)
    store.moments.append(dict(take_id=SESSION["id"], moment_id="m1", rules_version=MOMENT["rules"]))
    def save_first(self):
        existing = self.store.moments[0]
        if self.pending and not existing.get("first_review"):
            existing.update(self.pending)
        return _Result([existing])
    monkeypatch.setattr(_Query, "execute", save_first)
    monkeypatch.setattr(ai_page, "_latest", lambda *_: {})
    def listen(answer):
        return ai_page.save_label(store, "founder", SESSION["id"],
                                  dict(moment_id="m1", action="listen", trembling=answer))
    plan = listen("yes")
    assert [x["start_ms"] for x in plan["ranges"]] == [41000, 45000, 53000]
    assert listen("no")["answer"] == "yes"
    assert not store.rows
    store.moments[0].pop("first_review")
    words.clear()
    assert listen("yes")["ranges"] == []


def test_confirming_cause_resumes_before_intervention_without_counting_a_review(monkeypatch):
    store = _page(monkeypatch)
    first = {"answer": "yes", "prior_label": False, "reviewer": "founder",
             "version": "phrase-timing-v1", "ranges": []}
    state = dict(MOMENT, first_review=first, take_id=SESSION["id"], moment_id="m1", rules_version=MOMENT["rules"])
    store.moments.append(state)
    monkeypatch.setattr(ai_page, "_moments", lambda *_: [state])
    monkeypatch.setattr(ai_page, "_playback", lambda *_: (None, 134000))
    def update(query, changes):
        for row in query.rows:
            row.update(changes)
        return query
    monkeypatch.setattr(_Query, "update", update, raising=False)
    part = dict(id="a", start_ms=41000, end_ms=42100, comment="Unapproved", cause="hard_word")
    later = dict(id="b", start_ms=44000, end_ms=45000, comment="", cause="")
    body = dict(moment_id="m1", action="confirm_cause", fragments=[part, later],
                current="a", review={"choices": {}, "complete": False})
    with pytest.raises(Refusal):
        ai_page.save_label(store, "another", SESSION["id"], body)
    saved = ai_page.save_label(store, "founder", SESSION["id"], body)
    resumed = ai_page.open_recording(store, SESSION["id"])["moments"][0]
    assert not store.rows and resumed["trembling"] is None
    assert resumed["checkpoint"] == saved["checkpoint"]
    with monkeypatch.context() as skip:
        prior = {"other": {"trembling": "skip", "start_ms": 42099, "end_ms": 43000}}
        skip.setattr(ai_page, "_latest", lambda *_: prior)
        blocked = ai_page.save_label(store, "founder", SESSION["id"], body)
        assert blocked["checkpoint"]["can_propose"] is False
        assert ai_page.open_recording(store, SESSION["id"])["moments"][0]["checkpoint"] == blocked["checkpoint"]
    assert ai_page.open_recording(store, SESSION["id"])["moments"][0]["checkpoint"] == saved["checkpoint"]
    a, b = resumed["checkpoint"]["fragments"]
    assert a["cause"] == "hard_word" and a["comment"] == "" and not b["cause"]
    final = dict(moment_id="m1", trembling="yes", review={"choices": {}, "complete": True},
                 fragments=[dict(a, comment="Try this.", kind="coaching", intervention_id="i"),
                            dict(b, cause="can't tell", kind="skip")])
    ai_page.save_label(store, "founder", SESSION["id"], final)
    assert "checkpoint" not in ai_page.open_recording(store, SESSION["id"])["moments"][0]

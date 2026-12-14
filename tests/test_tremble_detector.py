"""STORY: A speaker practises one moment even if several fragments tremble.
OUTCOME: Only explicit labels train the detector. A second shaky fragment
    can move the moment up once, with no machine guess in the payload.
    Unvalidated models and models for other versions leave the order alone.
    The blind admin queue samples lower and higher pitch variation without
    changing practice ranks or using unauthorized recordings.
PROVES: test_pitch_authority, test_pitch_review_mixes_extremes_and_keeps_unmeasured_and_skip, test_pitch_review_reopens_blind_without_changing_original_ranks, test_dataset_uses_each_eligible_fragment_once, test_fragment_labels, test_rank_one_parent, test_reject_leakage.
"""
import json

import numpy as np
import pytest

from scripts import train_tremble
from services import tremble_detector as detector


def _track():
    # Deterministic contract signal, never used to publish weights.
    t = np.arange(600) / 100
    wobble = ((t > 3.2) & (t < 4.1)) | ((t > 5) & (t < 5.7))
    return 160 + wobble * 9 * np.sin(2 * np.pi * 6 * t), np.ones(len(t))


def _group():
    steady = detector.fragments(_track(), 0, 3000, {})
    trembling = detector.fragments(_track(), 3000, 6000, {})
    label = {"trembling": "yes", "fragment_start_ms": 3200, "fragment_end_ms": 4000}
    return [(0, train_tremble.examples(steady, {"trembling": "no"}), steady, 1., 1.),
            (1, train_tremble.examples(trembling, label), trembling, 0., 0.)]


def test_fragment_labels():
    rows = _group()[1][2]
    assert not train_tremble.examples(rows, {})
    assert not train_tremble.examples(rows, {"trembling": "skip"})
    assert len(train_tremble.examples(rows, {"trembling": "no"})) == len(rows)
    yes = {"trembling": "yes", "fragment_start_ms": 5000, "fragment_end_ms": 5200}
    assert len(train_tremble.examples(rows, yes)) == 1
    assert not detector.fragments((np.ones(100), np.zeros(100)), 0, 1000, {})


def test_dataset_uses_each_eligible_fragment_once(monkeypatch):
    from services import ai_page
    good = {"id": "safe", "start_ms": 3200, "end_ms": 3400}
    parts = [good, {**good, "id": "duplicate"}, {"id": "other", "start_ms": 5000, "end_ms": 5200}]
    labels = {"clip": {"trembling": "yes", "fragments": parts}}
    monkeypatch.setattr(ai_page, "_ready_takes", lambda *_: [{"id": "t", "labeled": 1}])
    monkeypatch.setattr(ai_page, "_visible", lambda *_: {"principal": "p", "source": "audit_upload"})
    monkeypatch.setattr(ai_page, "_latest", lambda *_: labels)
    monkeypatch.setattr(ai_page, "_recording", lambda *_: {"audio_url": "test"})
    monkeypatch.setattr(ai_page, "_shifts", lambda *_: {})
    monkeypatch.setattr(ai_page, "picker_report", lambda *_: ([{"id": "clip"}], {}))
    monkeypatch.setattr(ai_page, "_snippet_window", lambda *_: (3000, 6000))
    monkeypatch.setattr(train_tremble.vv_suite, "_recording_pcm", lambda *_: np.zeros(96000))
    monkeypatch.setattr(detector, "contour", lambda *_: _track())
    assert len(next(train_tremble.dataset(None))[2][0][1]) == 2
    labels["blocked"] = {"trembling": "skip", "start_ms": 5999, "end_ms": 8000}
    assert not list(train_tremble.dataset(None))
    labels["blocked"]["start_ms"] = 6000
    assert len(next(train_tremble.dataset(None))[2][0][1]) == 2
    labels["clip"] = {"trembling": "no", "blind": True, "fragment_review": {"assisted": True}}
    assert not list(train_tremble.dataset(None))


def test_reject_leakage():
    group = _group()
    with pytest.raises(ValueError, match="overlap"):
        train_tremble.train([("train", "person", group), ("test", "person", group)])


def test_rank_one_parent(tmp_path, monkeypatch):
    group = _group()
    path = tmp_path / "model.json"
    monkeypatch.setenv("TREMBLE_DETECTOR_JSON", str(path))
    monkeypatch.setattr(detector, "contour", lambda _: _track())
    candidates = [{"id": "steady"}, {"id": "trembling"}]
    pieces = [{"id": row["id"], "metrics": {}, "start_ms": i * 3000, "dur_ms": 3000}
              for i, row in enumerate(candidates)]
    model = train_tremble.train([("train", "one", group), ("test", "two", group)])
    path.write_text(json.dumps(model))
    assert detector.active() is None
    model = train_tremble.train([("train" if i < 10 else "test", str(i), group) for i in range(15)])
    path.write_text(json.dumps(model))
    detector.annotate(np.zeros(96000), pieces)
    assert detector.order(candidates, pieces) == candidates[::-1]
    pieces[1]["metrics"]["tremble_rank"]["model"] = "previous"
    assert detector.order(candidates, pieces) == candidates


def test_pitch_review_mixes_extremes_and_keeps_unmeasured_and_skip():
    from services import ai_page, pitch_review
    t = np.arange(100) / 100
    levels = [2, 4, 0, 3, 5, 6, 9, 12]
    hz = np.concatenate([180 + a * np.sin(2 * np.pi * 6 * t) for a in levels])
    strength = np.ones_like(hz)
    strength[:100] = 0
    moments = [dict(id=str(i), start_ms=i * 1000, end_ms=i * 1000 + 1000)
               for i in range(len(levels))]
    blocked = ai_page.Exclusions({"7": {"trembling": "skip"}}, moments)
    order = pitch_review.sample((hz, strength), moments, blocked, "fixed")
    assert order[0] == 0 and order[7] == 7
    assert set(order[1:4]) == {2, 5, 6}
    assert sorted(order) == list(range(len(moments)))
    assert order == pitch_review.sample((hz, strength), moments, blocked, "fixed")
    assert pitch_review.sample((hz, strength * 0), moments, blocked, "fixed") == list(range(8))


def test_pitch_review_reopens_blind_without_changing_original_ranks(monkeypatch):
    from types import SimpleNamespace
    from services import ai_page, db, pitch_review, vv_suite
    from tests.test_ai_page import _Store, SESSION

    take = SESSION["id"]
    store = _Store()
    store.moments = [dict(moment_id=str(i), rank=i, take_id=take, rules_version=ai_page.RULES,
                          start_ms=i * 1000, end_ms=i * 1000 + 1000) for i in range(6)]
    store.rows = [dict(take_id=take, moment_id="0", trembling="skip")]
    cache = {}
    jobs = []
    broker = SimpleNamespace(get=cache.get, set=lambda k, v, **kw: cache.setdefault(k, v)
                             if kw.get("nx") else cache.update({k: v}),
                             mget=lambda keys: [cache.get(k) for k in keys], delete=cache.pop)
    monkeypatch.setattr(pitch_review.job_queue, "get_redis", lambda: broker)
    monkeypatch.setattr(pitch_review.job_queue, "enqueue", lambda job, key, **kw: jobs.append(key) or True)
    monkeypatch.setattr(db, "db", store)
    monkeypatch.setattr(ai_page, "_visible", lambda *_: dict(SESSION))
    monkeypatch.setattr(ai_page, "_recording", lambda *_: {"storage_path": "private"})
    monkeypatch.setattr(vv_suite, "_recording_pcm", lambda _: np.zeros(96000))
    monkeypatch.setattr(detector, "contour", lambda _: _track())
    original = ai_page._moments(store, SESSION)
    pitch_review.schedule([take])
    assert pitch_review.review_order(take, original) == original
    assert jobs == [take]
    pitch_review.prepare(take)
    shown = ai_page.open_recording(store, take)["moments"]
    assert {m["id"] for m in shown[1:4]} == {"3", "4", "5"}
    assert shown[0]["trembling"] == "skip"
    assert all(not {"score", "rank", "pitch", "suggestion"}.intersection(m) for m in shown)
    assert ai_page._moments(store, SESSION) == original
    assert len(store.rows) == 1
    assert pitch_review.review_order(take, original[:-1]) == original[:-1]


def test_pitch_authority(monkeypatch):
    from services import ai_page, db, pitch_review
    from types import SimpleNamespace
    from tests.fakes import FakeSupabaseClient

    client = FakeSupabaseClient()
    monkeypatch.setattr(db, "db", SimpleNamespace(client=client))
    monkeypatch.setattr(pitch_review.job_queue, "get_redis", lambda: object())
    monkeypatch.setattr(ai_page, "_moments", lambda *_: pytest.fail("No authority for this import"))
    monkeypatch.setattr(ai_page, "_visible", lambda *_: None)
    pitch_review.prepare("removed")
    monkeypatch.setattr(ai_page, "_visible", lambda *_: dict(recording_id="rec", source="training_import"))
    pitch_review.prepare("unregistered")

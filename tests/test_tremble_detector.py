"""STORY: A speaker practises one moment even if several fragments tremble.
OUTCOME: Only explicit labels train the detector. A second shaky fragment
    can move the moment up once, with no machine guess in the payload.
    Unvalidated models and models for other versions leave the order alone.
PROVES: test_fragment_labels, test_rank_one_parent, test_reject_leakage.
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

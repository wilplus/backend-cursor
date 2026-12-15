"""Fit N796 offline. Usage: python -m scripts.train_tremble OUTPUT.json

Use the approved backend environment, penn==1.0.0, matching torch/torchaudio
and FCNF0_CHECKPOINT pointing to the verified local fcnf0++.pt. No uploads.
Consented personal Takes and separately authorized imports (--rights). No recordings,
names, fragment vectors or utterances in the candidate artifact. A candidate
must beat both fallback orders on held-out speakers before it can be loaded.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from uuid import uuid4
from collections import defaultdict
import json
from pathlib import Path

import numpy as np

from services import tremble_training as eligibility
from services import ai_page, fcnf0, practice_chat, tremble_detector as detector, vv_suite


def examples(rows, label):
    """No applies to the moment. Only the marked interval is evidence for Yes."""
    if label.get("trembling") == "no":
        return [r[2] for r in rows]
    if label.get("trembling") != "yes":
        return []
    start, end = label.get("fragment_start_ms"), label.get("fragment_end_ms")
    if not isinstance(start, int) or not isinstance(end, int) or end <= start:
        return []
    return [x for a, b, x in rows if start <= a and b <= end]


def _current(db, take_id, auth, labels, rights):
    take = ai_page._visible(db, take_id)
    return bool(take and eligibility.authority(db, take, rights) == auth and ai_page._latest(db, take_id) == labels)


def dataset(db, *, trace=None, rights=None):
    for take_id in eligibility.reviewed(db):
        take = ai_page._visible(db, take_id)
        if not take:
            continue
        auth = eligibility.authority(db, take, rights)
        if not auth:
            continue
        key, grant, split = auth
        labels = ai_page._latest(db, take_id)
        clips, report = ai_page.picker_report(db, take)
        clips = eligibility.with_fallback(db, take, clips)
        decisions = eligibility.selection(db, take, labels, clips, auth)
        if not any(d.status == split + "_pending_audio" for d in decisions.values()):
            continue
        recording = ai_page._recording(db, take)
        ref = recording.get("audio_url") or recording.get("storage_path")
        if not ref:
            continue
        signal = vv_suite._recording_pcm(ref)
        if signal is None:
            continue
        track = fcnf0.contour(signal)
        admin = ai_page._shifts(db, take, clips)
        speaker = practice_chat._strengths(report)
        group, lineage = [], []
        for clip in clips:
            ident = str(clip["id"])
            label = labels.get(ident)
            bounds = ai_page._snippet_window(clip)
            if not label or label.get("trembling") not in ("yes", "no") or not bounds:
                continue
            decision = decisions[ident]
            if decision.status != split + "_pending_audio":
                continue
            vocal = ((clip.get("metrics") or {}).get("vv") or {}).get("vocal") or {}
            rows = detector.fragments(track, *bounds, vocal)
            if not rows:
                continue
            selected = examples(rows, label) if label["trembling"] == "no" else []
            seen = set()
            origins = [(None, a, b) for a, b, _ in rows] if selected else []
            for part in decision.parts:
                a, b = part["start_ms"], part["end_ms"]
                # Snap inwards so rounding to a contour frame never adds context.
                a, b = (a + 9) // 10 * 10, b // 10 * 10
                for start, end, vector in detector.fragments(track, a, b, vocal):
                    if a <= start < end <= b and (start, end) not in seen:
                        seen.add((start, end))
                        selected.append(vector)
                        origins.append((part["id"] if "id" in part else None, start, end))
            if not selected:
                continue
            if trace is not None and split == "train":
                lineage.append((selected, label["id"], grant, decision.provenance, origins))
            group.append((int(label["trembling"] == "yes"), selected, rows,
                          ai_page._size(admin.get(ident, {})), speaker.get(ident, 0.)))
        if group and _current(db, take_id, auth, labels, rights):
            if trace is not None:
                trace.append((take_id, auth, labels, lineage))
            yield split, key, group


def fit(groups, *, on_fit=None):
    # Each class contributes half the loss. Long recordings cannot turn a
    # single No label into hundreds of independent votes.
    moments = [item for group in groups for item in group]
    counts = [sum(item[0] == y for item in moments) for y in (0, 1)]
    if not min(counts):
        raise ValueError("Both Yes and No judgements are required")
    x = np.stack([v for _, selected, *_ in moments for v in selected])
    y = np.array([label for label, selected, *_ in moments for _ in selected])
    w = np.array([.5 / counts[label] / len(selected)
                  for label, selected, *_ in moments for _ in selected])
    mean = w @ x
    scale = np.maximum(np.sqrt(w @ ((x - mean) ** 2)), 1e-6)
    z = np.clip((x - mean) / scale, -6, 6)
    weights = np.zeros(x.shape[1])
    bias = 0.
    for _ in range(500):
        p = 1 / (1 + np.exp(-np.clip(z @ weights + bias, -40, 40)))
        error = w * (p - y)
        weights -= .15 * (z.T @ error + .02 * weights)
        bias -= .15 * error.sum()
    if on_fit:
        on_fit(moments, w)
    return dict(version=detector.VERSION, features=list(detector.FEATURES), mean=mean.tolist(),
                scale=scale.tolist(), weights=weights.tolist(), bias=float(bias), validated=False)


def evaluate(model, held):
    """Compare within-Take Yes/No order. Ties count half. Equal speaker weight."""
    results = defaultdict(list)
    for key, group in held:
        pos, neg = [], []
        for label, _, rows, admin, speaker in group:
            (pos if label else neg).append([detector.predict(model, rows), admin, speaker])
        if pos and neg:
            delta = np.asarray(pos)[:, None, :] - np.asarray(neg)[None, :, :]
            results[key].append(((delta > 0) + .5 * (delta == 0)).mean(axis=(0, 1)))
    if not results:
        raise ValueError("Need held-out speakers with Yes and No in the same Take")
    scores = np.mean([np.mean(values, axis=0) for values in results.values()], axis=0)
    return dict(speakers=len(results), detector=float(scores[0]), admin=float(scores[1]), speaker=float(scores[2]))


def train(data, *, on_fit=None):
    training, held = [], []
    speakers = set()
    for split, key, group in data:
        if split == "train":
            training.append(group)
            speakers.add(key)
        elif split == "test":
            held.append((key, group))
    if speakers.intersection(key for key, _ in held):
        raise ValueError("Speaker overlap")
    model = fit(training, on_fit=on_fit) if on_fit else fit(training)
    report = evaluate(model, held)
    model["evaluation"] = report
    model["training_speakers"] = len(speakers)
    # Conservative initial promotion floor. No automatic deployment.
    model["validated"] = (len(speakers) >= 10 and report["speakers"] >= 5 and
                          report["detector"] > max(.5, report["admin"], report["speaker"]))
    return model


def train_recorded(db, rights=None):
    """Only a completed fit and evaluation issue receipts."""
    trace, receipts = [], []
    groups = list(dataset(db, trace=trace, rights=rights))
    run_id = str(uuid4())
    origins = {id(selected): (label, grant, source, times)
               for _, _, _, lineage in trace for selected, label, grant, source, times in lineage}

    def verify():
        for take_id, auth, labels, _ in trace:
            if not _current(db, take_id, auth, labels, rights):
                raise ValueError("Review or authority changed")

    def record(moments, weights):
        index = 0
        for y, selected, *_ in moments:
            label, grant, source, times = origins[id(selected)]
            if len(times) != len(selected):
                raise ValueError("Incomplete window lineage")
            windows = []
            for fragment, start, end in times:
                weight = float(weights[index])
                index += 1
                if not np.isfinite(weight) or weight <= 0:
                    raise ValueError("Invalid training weight")
                windows.append(dict(fragment=fragment, start_ms=start, end_ms=end,
                                    provenance=source, target=y, weight=weight))
            receipts.append(dict(run_id=run_id, label_id=label, grant_id=grant, windows=windows))
        if index != len(weights):
            raise ValueError("Untracked weights")

    verify()
    model = train(groups, on_fit=record)
    verify()
    fingerprint = hashlib.sha256(json.dumps(model, allow_nan=False).encode()).hexdigest()
    return model, {"run_id": run_id, "model_sha256": fingerprint, "receipts": receipts}


def write_private(path, data):
    with open(path, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
        json.dump(data, stream, allow_nan=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("output", nargs="?", type=Path)
    mode.add_argument("--check", metavar="TAKE_ID", help="Check eligibility without loading audio or fitting")
    parser.add_argument("--rights", type=Path, help="Operator's private permission register for imports")
    args = parser.parse_args()
    from services.db import db
    if args.check:
        print(json.dumps(eligibility.check(db, args.check, args.rights)))
        return
    receipts = args.output.with_suffix(".receipts.json")
    if args.output.exists() or receipts.exists():
        raise FileExistsError("Choose a new private output path")
    fcnf0.checkpoint()
    model, report = train_recorded(db, args.rights)
    write_private(receipts, report)
    write_private(args.output, model)
    print("Run", report["run_id"], model["evaluation"], "validated:", model["validated"])


if __name__ == "__main__":
    main()

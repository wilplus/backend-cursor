"""Fit N796 offline. Usage: python -m scripts.train_tremble OUTPUT.json

Use the approved backend environment, penn==1.0.0, matching torch/torchaudio
and FCNF0_CHECKPOINT pointing to the verified local fcnf0++.pt. No uploads.
Only consented personal Takes, never a corpus processing grant. No recordings,
names, fragment vectors or utterances in the candidate artifact. A candidate
must beat both fallback orders on held-out speakers before it can be loaded.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path

import numpy as np

from services import ai_page, corpus_split, practice_chat, tremble_detector as detector, vv_suite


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


def dataset(db):
    for entry in ai_page._ready_takes(db):
        if not entry["labeled"]:
            continue
        take = ai_page._visible(db, entry["id"])
        if not take or take.get("source") != "audit_upload" or not take.get("principal"):
            continue
        key = str(take["principal"])
        split = corpus_split.corpus_split(key)
        labels = ai_page._latest(db, entry["id"])
        excluded = ai_page.Exclusions(labels)
        recording = ai_page._recording(db, take)
        ref = recording.get("audio_url") or recording.get("storage_path")
        if not ref:
            continue
        signal = vv_suite._recording_pcm(ref)
        if signal is None:
            continue
        track = detector.contour(signal)
        clips, report = ai_page.picker_report(db, take)
        admin = ai_page._shifts(db, take, clips)
        speaker = practice_chat._strengths(report)
        group = []
        for clip in clips:
            ident = str(clip["id"])
            label = labels.get(ident)
            bounds = ai_page._snippet_window(clip)
            if not label or label.get("trembling") not in ("yes", "no") or not bounds:
                continue
            if label.get("fragment_review") is not None:
                # Rejecting suggested slices is not a blind steady reference.
                continue
            if ident in excluded.partial or excluded.blocks(ident, *bounds):
                # Full-clip measurements also feed evaluation.
                continue
            vocal = ((clip.get("metrics") or {}).get("vv") or {}).get("vocal") or {}
            rows = detector.fragments(track, *bounds, vocal)
            if not rows:
                continue
            selected = examples(rows, label) if label["trembling"] == "no" else []
            seen = set()
            for part in ai_page.training_parts(label, excluded):
                a, b = part["start_ms"], part["end_ms"]
                if not bounds[0] <= a < b <= bounds[1]:
                    continue
                for start, end, vector in detector.fragments(track, a, b, vocal):
                    if a <= start < end <= b and (start, end) not in seen:
                        seen.add((start, end))
                        selected.append(vector)
            if not selected:
                continue
            group.append((int(label["trembling"] == "yes"), selected, rows,
                          ai_page._size(admin.get(ident, {})), speaker.get(ident, 0.)))
        if group and ai_page._visible(db, entry["id"]) and ai_page._latest(db, entry["id"]) == labels:
            yield split, key, group


def fit(groups):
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


def train(data):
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
    model = fit(training)
    report = evaluate(model, held)
    model["evaluation"] = report
    model["training_speakers"] = len(speakers)
    # Conservative initial promotion floor. No automatic deployment.
    model["validated"] = (len(speakers) >= 10 and report["speakers"] >= 5 and
                          report["detector"] > max(.5, report["admin"], report["speaker"]))
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    detector.checkpoint()
    from services.db import db
    model = train(dataset(db))
    with args.output.open("x") as stream:
        json.dump(model, stream, allow_nan=False)
    print(model["evaluation"], "validated:", model["validated"])


if __name__ == "__main__":
    main()

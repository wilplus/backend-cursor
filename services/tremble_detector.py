"""N796. Local FCNF0++ frames -> overlapping fragments -> one rank per moment.

Only the peak and detector fingerprint are retained in private snippet metrics.
Training and scoring use the same windows. No network model downloads.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)
CHECKSUM = "28d89add04722461f831249a338b74516a96dedd3301ed794c18953d51d1b960"
VERSION = "fcnf0pp-fragments-1"
FEATURES = ("voiced", "periodicity", "pitch_residual", "pitch_step", "reversals",
            "jitter_local", "shimmer_local", "hnr_db", "pitch_sd_st")
_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def checkpoint() -> Path:
    path = Path(os.environ["FCNF0_CHECKPOINT"])
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != CHECKSUM:
            raise ValueError("FCNF0++ checkpoint mismatch")
    return path


def contour(signal):
    import penn
    import torch

    audio = torch.as_tensor(np.asarray(signal, dtype=np.float32)).reshape(1, -1)
    # PENN caches a model globally. Serialize access within each worker.
    with _LOCK, torch.inference_mode():
        pitch, strength = penn.from_audio(audio, sample_rate=16000, hopsize=.01,
                                          fmin=60., fmax=550., checkpoint=checkpoint(),
                                          center="half-hop", batch_size=256)
    return pitch.cpu().numpy().ravel(), strength.cpu().numpy().ravel()


def _features(hz, confidence, vocal):
    ok = np.isfinite(hz) & (hz > 0) & np.isfinite(confidence) & (confidence >= .065)
    # Never measure a jump across silence. Remove deliberate linear intonation.
    t = np.flatnonzero(ok)
    if len(t) < 12:
        return None
    pitch = 12 * np.log2(hz[t])
    residual = pitch - np.polyval(np.polyfit(t, pitch, 1), t)
    adjacent = np.diff(t) == 1
    step = np.diff(residual)
    triples = adjacent[:-1] & adjacent[1:]
    if triples.sum() < 5:
        return None
    changes = (step[:-1] * step[1:] < 0)[triples]
    values = [ok.mean(), confidence[t].mean(), residual.std(),
              np.median(np.abs(step[adjacent])), changes.mean()]
    values.extend(vocal.get(name) or 0. for name in FEATURES[5:])
    return np.asarray(values, dtype=float) if np.isfinite(values).all() else None


def fragments(track, start_ms, end_ms, vocal):
    """Absolute half-open times, 200, 400 and 800 ms windows, half overlapping."""
    hz, periodicity = track
    first = max(0, (start_ms + 4) // 10)
    stop = min(len(hz), (end_ms + 4) // 10)
    if stop - first < 20:
        return []
    rows = []
    for width in sorted({min(stop - first, n) for n in (20, 40, 80)}):
        last = stop - width
        for i in [*range(first, last, width // 2), last]:
            j = i + width
            x = _features(hz[i:j], periodicity[i:j], vocal)
            if x is not None:
                rows.append((max(start_ms, i * 10), min(end_ms, j * 10), x))
    return rows


def predict(model, rows):
    x = np.stack([row[2] for row in rows])
    z = np.clip((x - model["mean"]) / model["scale"], -6, 6)
    return float(np.max(z @ model["weights"] + model["bias"]))


@lru_cache(maxsize=1)
def _load(path):
    raw = Path(path).read_bytes()
    model = json.loads(raw)
    if model["version"] != VERSION or model["features"] != list(FEATURES):
        raise ValueError("detector version mismatch")
    report = model["evaluation"]
    if (model["validated"] is not True or report["speakers"] < 5 or model["training_speakers"] < 10
            or not .5 <= max(.5, report["admin"], report["speaker"]) < report["detector"] <= 1):
        raise ValueError("unvalidated detector")
    for key in ("mean", "scale", "weights"):
        vector = np.asarray(model[key], dtype=float)
        if vector.shape != (len(FEATURES),) or not np.isfinite(vector).all():
            raise ValueError("invalid detector parameters")
    if min(model["scale"]) <= 0 or not np.isfinite(float(model["bias"])):
        raise ValueError("invalid detector scale or bias")
    return hashlib.sha256(raw).hexdigest(), model


def active():
    path = os.getenv("TREMBLE_DETECTOR_JSON")
    if not path:
        return None
    try:
        return _load(path)
    except (OSError, ValueError, TypeError, KeyError):
        logger.warning("Detector unavailable. Keeping existing order.")
        return None


def annotate(signal, pieces):
    """Called before persistence on authorized, already decoded PCM only."""
    loaded = active()
    if loaded is None or signal is None:
        return
    fingerprint, model = loaded
    try:
        track = contour(signal)
        for piece in pieces:
            start = int(piece.get("start_ms") or 0)
            metrics = piece["metrics"]
            vocal = (metrics.get("vv") or {}).get("vocal") or {}
            rows = fragments(track, start, start + int(piece["dur_ms"]), vocal)
            if rows:
                metrics["tremble_rank"] = {"model": fingerprint, "peak": predict(model, rows)}
    except Exception:
        logger.warning("FCNF0++ unavailable. Keeping existing order.", exc_info=True)


def order(moments, snippets):
    """Keep fallback-only rows in place. Never compare two different model versions."""
    loaded = active()
    if loaded is None:
        return moments
    scores = {}
    for clip in snippets:
        metrics = clip.get("metrics")
        rank = metrics.get("tremble_rank") if isinstance(metrics, dict) else None
        if not isinstance(rank, dict) or rank.get("model") != loaded[0]:
            continue
        peak = rank.get("peak")
        if isinstance(peak, (int, float)) and np.isfinite(peak):
            scores[str(clip["id"])] = peak
    known = [row for row in moments if row["id"] in scores]
    known.sort(key=lambda row: -scores[row["id"]])
    ranked = iter(known)
    return [next(ranked) if row["id"] in scores else row for row in moments]

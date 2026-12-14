"""Private, temporary sampling order for blind review (N807).

The queue and Redis contain no audio, pitch values, suggested labels or text.
Ranks in Postgres remain the original ranks for practice and evaluation.
"""
from __future__ import annotations

import hashlib
import json
import logging
import random

import numpy as np

from services import job_queue, tremble_detector
from services.chats import _rows, _table

logger = logging.getLogger(__name__)
_VERSION = "pitch-review-1"
_WAIT = b"pending"


def _key(take_id):
    return f"{job_queue.queue_name()}:{_VERSION}:" + hashlib.sha256(str(take_id).encode()).hexdigest()


def _lane():
    return job_queue.queue_name() + "-admin-pitch"


def _signature(moments):
    data = [(m["id"], m["start_ms"], m["end_ms"]) for m in moments]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def _claim(conn, take_id):
    key = _key(take_id)
    if conn.set(key, _WAIT, nx=True, ex=1800):
        if not job_queue.enqueue("services.pitch_review.prepare", str(take_id), queue=_lane()):
            conn.delete(key)


def schedule(ids):
    """Bound backfill per visit. Never make successful analysis depend on Redis."""
    if not ids or tremble_detector.active() is not None:
        return
    try:
        conn = job_queue.get_redis()
        if conn is None:
            return
        seen = conn.mget([_key(i) for i in ids])
        missing = [i for i, hit in zip(ids, seen) if not hit]
        for take_id in missing[:3]:
            _claim(conn, take_id)
    except Exception:
        logger.exception("Admin pitch scheduling unavailable")


def review_order(take_id, moments):
    """Only a complete permutation of this exact set can change display order."""
    if len(moments) < 2 or tremble_detector.active() is not None:
        return moments
    try:
        conn = job_queue.get_redis()
        if conn is None:
            return moments
        key = _key(take_id)
        cached = conn.get(key)
        if cached == _WAIT:
            return moments
        if cached:
            signature, order = json.loads(cached)
            if (signature == _signature(moments) and all(type(i) is int for i in order)
                    and sorted(order) == list(range(len(moments)))):
                return [moments[i] for i in order]
            conn.delete(key)
        _claim(conn, take_id)
    except Exception:
        logger.exception("Admin pitch order unavailable")
    return moments


def _variation(track, moment):
    # Look for repeated changes of pitch within connected voiced runs. Limit
    # abrupt octave jumps and remove the slope of normal rising/falling speech.
    a = max(0, moment["start_ms"] // 10)
    b = moment["end_ms"] // 10
    hz, confidence = (v[a:b] for v in track)
    valid = np.isfinite(hz) & (hz > 0) & np.isfinite(confidence) & (confidence >= .065)
    samples = np.flatnonzero(valid)
    values = []
    for run in np.split(samples, np.flatnonzero(np.diff(samples) > 1) + 1):
        if len(run) < 40:
            continue
        pitch = 12 * np.log2(hz[run])
        for start in range(0, len(run) - 39, 10):
            window = pitch[start:start + 40]
            if np.max(np.abs(np.diff(window))) > 3:
                continue
            x = np.arange(len(window))
            residual = window - np.polyval(np.polyfit(x, window, 1), x)
            # Ignore a single bend or an isolated noisy frame.
            smooth = np.convolve(residual, np.ones(5) / 5, mode="valid")
            signs = np.sign(smooth[np.abs(smooth) > .12])
            turns = np.count_nonzero(np.diff(signs))
            values.append(float(np.std(smooth)) if turns >= 3 else 0.)
    return max(values) if values else None


def sample(track, moments, excluded, seed):
    """Mix two high-variation candidates with a low one, hiding their positions."""
    scores = {}
    for i, moment in enumerate(moments):
        if not excluded.whole(moment):
            score = _variation(track, moment)
            if score is not None:
                scores[i] = score
    order = list(range(len(moments)))
    if len(set(scores.values())) < 2:
        return order
    rng = random.Random(seed)
    ranked = sorted(scores, key=lambda i: -scores[i])
    mixed = []
    while len(ranked) >= 3:
        group = [ranked[0], ranked[1], ranked[-1]]
        rng.shuffle(group)
        mixed.extend(group)
        ranked = ranked[2:-1]
    mixed.extend(ranked)
    for slot, selected in zip(scores, mixed):
        order[slot] = selected
    return order


def _authorized(db, take_id):
    from services import ai_page
    session = ai_page._visible(db, take_id)
    if not session or not session.get("recording_id"):
        return None
    if session.get("source") == "training_import":
        registration = _rows(_table(db, "corpus_import_registrations").select("basis_id")
                             .eq("session_id", take_id).eq("recording_id", session["recording_id"]))
        if not registration or not _rows(_table(db, "corpus_processing_bases").select("id")
                                         .eq("id", registration[0]["basis_id"])
                                         .eq("covers_source", "training_import").is_("retired_at", "null")):
            return None
    return session


def prepare(take_id):
    """Low-priority worker. Resolve ownership and consent at execution time."""
    from services import ai_page, vv_suite
    from services.db import db
    conn = job_queue.get_redis()
    if conn is None or tremble_detector.active() is not None:
        return
    session = _authorized(db, take_id)
    if not session:
        return
    moments = ai_page._moments(db, session)
    if len(moments) < 2:
        return
    labels = ai_page._latest(db, take_id)
    excluded = ai_page.Exclusions(labels, moments)
    # Do not let an already labeled moment occupy one of the priority slots.
    excluded.ids.update(labels)
    if sum(not excluded.whole(m) for m in moments) < 2:
        return
    recording = ai_page._recording(db, session)
    ref = recording.get("audio_url") or recording.get("storage_path")
    if not ref:
        return
    import httpx
    try:
        pcm = vv_suite._recording_pcm(ref)
    except httpx.HTTPError:
        # Keep signed URLs out of failed job traces.
        logger.warning("Admin pitch audio unavailable")
        return
    if pcm is None or not len(pcm):
        return
    # Bound the model's frame buffers even for a long presentation.
    tracks = []
    for i in range(0, len(pcm), 160000):
        chunk = pcm[i:i + 160000]
        if len(chunk) < 1600:
            chunk = np.pad(chunk, (0, 1600 - len(chunk)))
        tracks.append(tremble_detector.contour(chunk))
    track = tuple(np.concatenate(parts) for parts in zip(*tracks))
    signature = _signature(moments)
    order = sample(track, moments, excluded, signature)
    current = _authorized(db, take_id)
    if not current or current["recording_id"] != session["recording_id"]:
        return
    if labels != ai_page._latest(db, take_id):
        # A concurrent review changed eligibility. Allow the next open to retry.
        conn.delete(_key(take_id))
        return
    conn.set(_key(take_id), json.dumps([signature, order]), ex=7 * 86400)
    logger.info("Admin pitch order ready for %d moments", len(moments))


def serve():
    """One low-priority process outside the speaker pipeline, on the same host."""
    import sys
    from pathlib import Path

    from rq import SimpleWorker
    sys.path.append(str(Path(".pitch-packages").resolve()))
    logging.basicConfig(level=logging.INFO)
    tremble_detector.checkpoint()
    conn = job_queue.get_redis(for_worker=True)
    if conn is None:
        raise RuntimeError("Pitch review requires the queue broker")
    # Exercise the actual installed CPU wheel and verified weights before listening.
    tone = .25 * np.sin(2 * np.pi * 180 * np.arange(16000) / 16000)
    hz, _ = tremble_detector.contour(tone)
    if not abs(float(np.median(hz)) - 180) < 5:
        raise RuntimeError("Pitch self-check failed")
    logger.info("Admin FCNF0++ ready")
    SimpleWorker([_lane()], connection=conn).work()


if __name__ == "__main__":
    serve()

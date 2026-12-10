"""The VV moment picker, v0: which moment looks like which error (N710).

Flow step 2. A finished take uses this against the user's error and right-way pairs.

An ERROR SIGNATURE comes from each of the founder's Act it pairs (N709): the
error's VV suite minus the right way's, cue by cue, for the same line in the
same voice, so voice and words cancel out and only the mistake is left. Each
cue is divided by its usual step (``SCALES``) so the cues can be compared.

A CORPUS MOMENT is read against its own speaker: each cue of each clip
becomes how far it is from that recording's other clips (median and spread),
so "much faster than this speaker usually is" means the same for everyone.
A recording with fewer than ``MIN_CLIPS`` measured clips has no usual, and
gets no suggestions.

A moment LOOKS LIKE an error when its deviation points the same way as one
of that error's signatures (cosine) and is large enough; the closest wins,
with the cues that pulled it there. Below ``THRESHOLD`` it looks like
nothing. Nothing is trained: every new pair is one more signature, and every
corpus label the founder confirms or corrects in Training is a labelled
example for the next stage. Nothing here reaches a speaker.
"""
from __future__ import annotations

import logging
import math
import random
from statistics import median, pstdev
from typing import Any

logger = logging.getLogger(__name__)

RULES_VERSION = "vv-picker-1"
#: A recording's usual needs this many measured clips.
MIN_CLIPS = 6
#: The score a moment must reach to look like an error.
THRESHOLD = 0.35
#: The usual size of one meaningful step of each compared cue.
SCALES: dict[str, float] = {
    "pitch_mean_st": 2.0, "pitch_sd_st": 1.0, "pitch_range_st": 2.0, "pitch_end_slope": 10.0,
    "jitter_local": 0.005, "shimmer_local": 0.02, "hnr_db": 3.0,
    "loudness_sd_db": 2.0, "loudness_end_drop_db": 3.0, "alpha_ratio_db": 3.0, "hammarberg_db": 3.0,
    "speech_rate_wpm": 25.0, "articulation_rate_wpm": 25.0, "pause_share": 0.08, "words_per_run": 3.0,
    "fillers_per_100": 3.0, "hedges_per_100": 3.0, "repetitions_per_100": 2.0,
    "self_repairs_per_100": 2.0, "tag_questions_per_100": 2.0, "words_per_sentence": 5.0,
}


def flat(suite: Any) -> dict[str, float]:
    """The compared cues of one VV suite, numbers only."""
    if not isinstance(suite, dict):
        return {}
    cues = {**(suite.get("vocal") or {}), **(suite.get("verbal") or {})}
    return {key: float(cues[key]) for key in SCALES
            if isinstance(cues.get(key), (int, float)) and math.isfinite(cues[key])}


def signature(error: Any, correct: Any) -> dict[str, float]:
    """One pair's signature: error minus right way, in usual steps."""
    a, b = flat(error), flat(correct)
    return {key: (a[key] - b[key]) / SCALES[key] for key in a.keys() & b.keys()}


def kept_clip(recording: dict) -> dict:
    clips = recording.get("clips") or []
    chosen = recording.get("snippet_id")
    if chosen:
        return next((clip for clip in clips if str(clip.get("snippet_id")) == str(chosen)), {})
    return clips[0] if clips else {}


def signatures(recordings: list[dict], *, sources: dict | None = None) -> dict[str, list[dict[str, float]]]:
    """Collect signatures and optionally their exact source recordings and clips."""
    errors = {r["session_id"]: r for r in recordings if r.get("role", "error") == "error"}
    out: dict[str, list[dict[str, float]]] = {}
    for right in recordings:
        error = errors.get(str(right.get("pair_of") or "")) if right.get("role") == "correct" else None
        if not error or not error.get("pattern"):
            continue
        error_clip, right_clip = kept_clip(error), kept_clip(right)
        sig = signature(error_clip.get("vv"), right_clip.get("vv"))
        if any(abs(v) > 0.1 for v in sig.values()):
            pattern = str(error["pattern"])
            pairs = out.setdefault(pattern, [])
            if sources is not None:
                sources[pattern, len(pairs)] = {
                    "error_session_id": error["session_id"], "right_session_id": right["session_id"],
                    "error_snippet_id": error_clip.get("snippet_id"), "right_snippet_id": right_clip.get("snippet_id"),
                }
            pairs.append(sig)
    return out


def _against_stored(flats: dict[str, dict[str, float]], baseline: dict) -> dict[str, dict[str, float]]:
    """Step 6. Distance from the speaker's stored baseline, not this take's middle."""
    cues = baseline.get("cues") if isinstance(baseline.get("cues"), dict) else baseline
    out: dict[str, dict[str, float]] = {clip: {} for clip in flats}
    for key, scale in SCALES.items():
        slot = cues.get(key) if isinstance(cues, dict) else None
        if not isinstance(slot, dict):
            continue
        mean, sd = slot.get("mean"), slot.get("sd")
        if not isinstance(mean, (int, float)) or isinstance(mean, bool):
            continue
        spread = sd if isinstance(sd, (int, float)) and not isinstance(sd, bool) else 0.0
        spread = max(float(spread), scale * 0.5)
        for clip, heard in flats.items():
            if key in heard:
                out[clip][key] = (heard[key] - float(mean)) / spread
    return out


def library_suites(recordings: list[dict]) -> dict[str, Any]:
    """Stored VV suites on acted clips.

    A short recording with no speaker baseline is read against these. The
    warm-up baseline, when it is ready, is applied first and is not replaced.
    """
    out: dict[str, Any] = {}
    for recording in recordings:
        for index, clip in enumerate(recording.get("clips") or []):
            suite = clip.get("vv")
            if isinstance(suite, dict):
                out[f"{recording.get('session_id')}:{clip.get('snippet_id') or index}"] = suite
    return out


def _from_library(suites: dict[str, Any], recordings: list[dict]) -> dict[str, dict[str, float]]:
    """Distance from the acted library's usual. Empty when that pool is short."""
    own = {clip: flat(suite) for clip, suite in suites.items()}
    own = {clip: cues for clip, cues in own.items() if cues}
    pooled = {clip: flat(suite) for clip, suite in library_suites(recordings).items()}
    pooled = {clip: cues for clip, cues in pooled.items() if cues}
    pooled.update({f"clip:{key}": value for key, value in own.items()})
    if len(pooled) < MIN_CLIPS:
        return {}
    out: dict[str, dict[str, float]] = {clip: {} for clip in own}
    for key, scale in SCALES.items():
        values = [cues[key] for cues in pooled.values() if key in cues]
        if len(values) < MIN_CLIPS:
            continue
        middle = float(median(values))
        spread = max(pstdev(values), scale * 0.5)
        for clip, cues in own.items():
            if key in cues:
                out[clip][key] = (cues[key] - middle) / spread
    return {clip: cues for clip, cues in out.items() if cues}


def deviations(suites: dict[str, Any], baseline: dict | None = None) -> dict[str, dict[str, float]]:
    """Each clip's cues as distance from the speaker's usual, in steps of spread.

    Step 6. A stored baseline is used when it is ready. Otherwise the
    recording's own middle, which needs ``MIN_CLIPS`` measured clips.
    Library pairs are not normalised here.
    """
    flats = {clip: flat(s) for clip, s in suites.items()}
    flats = {clip: f for clip, f in flats.items() if f}
    if isinstance(baseline, dict) and baseline.get("cues"):
        from services.vv_baseline import ready
        if ready(baseline):
            return _against_stored(flats, baseline)
    if len(flats) < MIN_CLIPS:
        return {}
    out: dict[str, dict[str, float]] = {clip: {} for clip in flats}
    for key, scale in SCALES.items():
        values = [f[key] for f in flats.values() if key in f]
        if len(values) < MIN_CLIPS:
            continue
        middle = median(values)
        spread = max(pstdev(values), scale * 0.5)
        for clip, f in flats.items():
            if key in f:
                out[clip][key] = (f[key] - middle) / spread
    return out


def _cosine(a: dict[str, float], b: dict[str, float]) -> tuple[float, list[str]]:
    keys = a.keys() & b.keys()
    dot = sum(a[k] * b[k] for k in keys)
    na = math.sqrt(sum(a[k] ** 2 for k in keys))
    nb = math.sqrt(sum(b[k] ** 2 for k in keys))
    if not keys or not na or not nb:
        return 0.0, []
    pulls = sorted((k for k in keys if a[k] * b[k] > 0), key=lambda k: -(a[k] * b[k]))
    return dot / (na * nb), pulls[:3]


def suggest(deviation: dict[str, float], sigs: dict[str, list[dict[str, float]]],
            *, sources: dict | None = None) -> dict | None:
    """What one moment looks like, or None."""
    if not deviation:
        return None
    best: dict | None = None
    best_score = THRESHOLD
    for name, pairs in sigs.items():
        for index, sig in enumerate(pairs):
            comparable = {key: value for key, value in deviation.items() if abs(sig.get(key, 0.0)) > 0.1}
            if not comparable:
                continue
            size = min(1.0, math.sqrt(sum(v * v for v in comparable.values()) / len(comparable)))
            cosine, cues = _cosine(comparable, sig)
            score = max(cosine, 0.0) * size
            if score >= THRESHOLD and (best is None or score > best_score):
                best_score = score
                best = {"pattern": name, "score": round(score, 2), "cues": cues}
                if sources is not None:
                    best["source_pair"] = sources[name, index]
    return best


def _decision_evidence(suites, recordings, baseline, sigs, sources, devs, report):
    from services.feedback_data_contract import content_hash
    from services.vv_baseline import ready

    comparisons = [{"pattern": pattern, "source_pair": sources[pattern, index], "signature": signature}
                   for pattern, pairs in sigs.items() for index, signature in enumerate(pairs)]
    pool = {clip: {"version": suite.get("version"), "cues": flat(suite)}
            for clip, suite in library_suites(recordings).items()}
    reference = "speaker_baseline" if isinstance(baseline, dict) and ready(baseline) else report["normalisation"]
    return {
        "source": "review_time_picker",
        "rules": report["rules"],
        "threshold": THRESHOLD,
        "normalisation": reference,
        "baseline_version": baseline.get("version") if reference == "speaker_baseline" else None,
        "clips": {clip: {"vv_version": suite.get("version"), "measurements": flat(suite),
                         "deviation": devs.get(clip) or {}, "suggestion": report["suggestions"].get(clip)}
                  for clip, suite in suites.items() if isinstance(suite, dict)},
        "library": {"revision": content_hash({"comparisons": comparisons, "pool": pool}),
                    "comparisons": comparisons, "normalisation_clips": list(pool)},
    }


def clip_scores(devs: dict[str, dict[str, float]],
               sigs: dict[str, list[dict[str, float]]]) -> dict[str, float]:
    """The score ``suggest`` uses, including clips under the threshold.

    This is that ranking read from the steady end. It does not score a clip
    a second way.
    """
    scores: dict[str, float] = {}
    for clip, deviation in devs.items():
        best = 0.0
        if deviation:
            best = _best_score(deviation, sigs)
        scores[clip] = best
    return scores


def _best_score(deviation: dict[str, float], sigs: dict[str, list[dict[str, float]]]) -> float:
    best = 0.0
    for pairs in sigs.values():
        for sig in pairs:
            comparable = {key: value for key, value in deviation.items() if abs(sig.get(key, 0.0)) > 0.1}
            if not comparable:
                continue
            size = min(1.0, math.sqrt(sum(value * value for value in comparable.values()) / len(comparable)))
            cosine, _cues = _cosine(comparable, sig)
            best = max(best, max(cosine, 0.0) * size)
    return best


def _windows_overlap(left: dict, right: dict) -> bool:
    return left["start_ms"] < right["end_ms"] and right["start_ms"] < left["end_ms"]


def steady_offers(scores: dict[str, float], suggestions: dict, clips: list[dict],
                  *, rng: Any = None) -> dict | None:
    """The two steadiest clips, in random order, never overlapping a flagged one.

    ``scores`` is ``clip_scores``. A flagged clip is one ``suggest`` would
    name. Fewer than two free clips offers nothing.
    """
    flagged = {str(clip) for clip in suggestions}
    blocked = [clip for clip in clips if str(clip.get("id")) in flagged]
    free = [clip for clip in clips if str(clip.get("id")) not in flagged
            and not any(_windows_overlap(clip, other) for other in blocked)]
    free.sort(key=lambda clip: (
        scores.get(str(clip.get("id")), 0.0), clip.get("start_ms") or 0, str(clip.get("id")),
    ))
    if len(free) < 2:
        return None
    shown = free[:2]
    steadier = shown[0]
    (rng or random).shuffle(shown)
    candidates: list[dict] = []
    steadier_label = "a"
    for index, clip in enumerate(shown):
        label = "ab"[index]
        if str(clip.get("id")) == str(steadier.get("id")):
            steadier_label = label
        candidates.append({
            "label": label, "snippet_id": str(clip.get("id")),
            "start_ms": clip.get("start_ms"), "end_ms": clip.get("end_ms"),
            "cues": clip.get("cues") if isinstance(clip.get("cues"), dict) else {},
        })
    return {
        "candidates": candidates, "steadier": steadier_label,
        "shown_order": [item["snippet_id"] for item in candidates],
    }


def for_recording(suites: dict[str, Any], recordings: list[dict],
                  baseline: dict | None = None, *, retain_evidence: bool = False) -> dict:
    """Suggestions for every clip of one recording.

    Step 6. ``baseline`` is the speaker's stored VV baseline and wins when
    it is ready. A short recording with no baseline is read against the
    acted library when that library has enough measured clips. Library
    pairs keep the signature they already have.
    """
    sources: dict = {}
    sigs = signatures(recordings, sources=sources)
    devs = deviations(suites, baseline)
    own = bool(devs)
    if not devs:
        devs = _from_library(suites, recordings)
    report = {
        "rules": RULES_VERSION,
        "errors": {name: len(pairs) for name, pairs in sigs.items()},
        "baseline": own,
        "normalisation": "recording" if own else ("library" if devs else "none"),
        "suggestions": {clip: s for clip, d in devs.items() if (s := suggest(d, sigs, sources=sources))},
    }
    if retain_evidence:
        report["evidence"] = _decision_evidence(suites, recordings, baseline, sigs, sources, devs, report)
    return report

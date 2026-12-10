"""Voice-confidence composite (founder spec 2026-07-27, sourced to Jiang & Pell
2017, Speech Communication 88:106-126) — the DELIVERY half of the L2 blend.

WHAT IT IS. Per piece, a fixed, acoustic-only composite characterising HOW A
DELIVERY SOUNDS. It places the moment on one delivery-signal scale running from
-1.0 (the cue cluster at its least marked: compressed pitch and loudness range,
more pausing, slower rate, rising terminal contour) through 0.0 (the neutral
dead zone) to +1.0 (the cue cluster at its most marked: wide pitch and loudness
range, less pausing, faster rate, falling terminal contour).

THE SCALE DESCRIBES THE AUDIO, NOT THE SPEAKER (2026-09-17, from
legal/phase1-2026.1/02-power-score-classification-v1.0-DRAFT.md §9). It makes no
claim about what a speaker feels, intends, or is: it reports where seven
measured acoustic cues sit relative to that same speaker's own baseline.
Whether a listener would call a given reading "confident" is a separate,
qualitative judgement that this module does not make and must not be read as
making. Under the CONSTRUCT fence a measured state traces to one written
operational definition asking exactly one thing — this paragraph is that
definition, and the band labels below are named to match it rather than to
contradict it.

Seven cues read off the metrics blob the pipeline already computes, each
z-scored against the SPEAKER'S OWN baseline (never absolute across
speakers/rooms — the paper normalizes within-speaker and so do we), signed
toward confidence, weighted-summed, and squashed through tanh with a NEUTRAL
DEAD ZONE so a middling clip reads middling instead of being forced to a pole.

WHY IT EXISTS. power_score's `activation` term is fed by ``overall_score``,
which services/lab_recording.py computes as
``0.5 * topic_stickiness + 0.5 * slide_stickiness`` — both LLM reads over the
TRANSCRIPT TEXT. So before this module the "blended" ranking (L2) carried no
delivery/acoustic term at all; acoustics only gated which pieces were eligible
to be ranked (services/snippet_salience.py). This adds the missing half as its
OWN term, ALONGSIDE stickiness rather than replacing it (founder: "the
confidence of the voice score is one thing; the topic stickiness is another
thing and it is combined to give me the ultimate score").

THE CUES (direction from the paper; weights are OURS and provisional).
  1 pitch range      f0_sd              wider  → +confident   [Table 3: 1.32 vs 1.09]
  2 loudness range   dynamic_db         wider  → +confident   [Table 3: 1.47 vs 1.17] Tier-A
  3 mean pitch       f0_mean            higher → -confident   [Table 3: 0.51 vs 0.70]
  4 speech rate      wpm                faster → +confident   [Table 3 duration: 1.11 vs 1.38]
  5 pausing          pause_ratio/_ms    more   → -confident   [abstract + Table 4] Tier-A
  6 terminal contour f0_mid_end_delta   falls  → +confident   [Sec 3.2.1.1, Fig 4a]
  7 energy contour   intensity_envelope decays → +confident   [Sec 3.1.1.4, 3.2.1.3]

UNIVERSAL CALCULATION (v3, founder amendment 2026-08-29).
Every speaker uses this one fixed cue contract. The active application neither
collects demographic routing fields nor infers them from pitch. Values created
under retired routed contracts are incomparable and cannot rank until they are
recomputed with this version.

SIGN NOTE ON CUE 6 — read this before "fixing" it. The spec sheet says
"negative f0_mid_end_delta (falls at end) -> +confidence". Our field is
``mean(middle third) - mean(last third)`` (services/audio_metrics.py), so a
voice that FALLS at the end yields a POSITIVE delta. The construct is
"falling terminal contour = confident"; in THIS codebase's convention that is
``sign = +1``. Flipping it to -1 to match the spec sheet's wording would invert
the cue.

DELIBERATELY EXCLUDED (spec sheet, "DO NOT USE"):
  * HNR / jitter / shimmer — track confidence in the paper, but this composite
    does not use them. vv_suite measures jitter_local, shimmer_local and
    hnr_db for the moment picker. Bare autocorrelation at 16 kHz cannot
    produce them.
  * MFCC / spectral / chroma — no confidence mapping, absolute-scale, and only
    computed for the LLM-budget pieces (partial coverage).
  * emphasis_per_min / pause_regularity — plausible, not validated in the
    paper. Exploratory only; not in the composite.

FENCES.
  * AC-9 — internal ONLY. The score, the band, and the cue z-scores never reach
    a user payload. Fence-tested in test_voice_confidence.py.
  * CONSTRUCT — this is "confidence", not the retired charisma/stress score
    vocabulary, and it is never surfaced as a number, ratio, or badge.
  * BLIND COACH — NOT learned and NOT on the coach packet. Fixed
    literature-tilted weights, so it cannot anchor a labeling coach to a
    model's opinion.
  * LIVE LOOP — pure + best-effort. Every entry point returns None/no-op rather
    than raising; a missing baseline means SILENCE, never a fabricated 0.0.

VALIDATION GATE (founder spec, "before trusting the label"). This module sets
DIRECTIONS, not proven weights. It computes and persists by default so a sample
can be drawn, but it enters the RANKING only behind
``VOICE_CONFIDENCE_RANKING_ENABLED`` (default OFF). Flip it once the composite
has been anchored against blinded human confidence ratings — see
scripts/export_confidence_validation.py.

The version stamp is bumped because a sample must not silently mix values
produced under different feature-weighting contracts.
"""
from __future__ import annotations

import logging
import math
import os
from typing import Any, Optional

logger = logging.getLogger(__name__)

# v3 is one universal calculation and is incomparable with retired values.
VERSION = "voice-confidence-universal-v3"
_VERSION = VERSION

# ── the five band labels ────────────────────────────────────────────────────
#
# DELIVERY-SIGNAL TERMS, NOT PREDICATES ABOUT A PERSON (2026-09-17). These read
# "confident" / "close_to_confident" / "neutral" / "unconfident" / "doubtful"
# until this date. `doubtful` and `unconfident` are claims about a speaker's
# state, and the AI Act determination
# (legal/phase1-2026.1/02-power-score-classification-v1.0-DRAFT.md §7.2) rests
# on the opposite framing — that the composite characterises how a delivery
# SOUNDS. Counsel reading `band() -> "doubtful"` would have been reading the
# source contradict the document they were being asked to sign.
#
# NOT COSMETIC. The CONSTRUCT fence requires every measured state to trace to
# one written operational definition asking exactly one thing; the module's
# definition and the product's framing were not the same definition, which is
# the defect that retired the charisma construct on 2026-08-13.
#
# THE VERSION IS DELIBERATELY NOT BUMPED. The score maths is untouched, so old
# stamps stay comparable and must keep ranking; `register_phase1_policy_v1`
# also hard-requires pipeline_version = 'voice-confidence-universal-v3'. A bump
# here would break registration AND orphan every stamped row until backfilled,
# to rename a string. Old rows keep their old band forever — see
# `normalize_band`, which is how every reader must compare them.
BAND_HIGH = "delivery_signal_high"
BAND_MID_HIGH = "delivery_signal_mid_high"
BAND_NEUTRAL = "delivery_signal_neutral"
BAND_MID_LOW = "delivery_signal_mid_low"
BAND_LOW = "delivery_signal_low"

BANDS = (BAND_HIGH, BAND_MID_HIGH, BAND_NEUTRAL, BAND_MID_LOW, BAND_LOW)

# Persisted history. metrics["voice_confidence"]["band"] carries these strings
# on every row stamped before the rename, and nothing re-stamps history.
_RETIRED_BAND_LABELS = {
    "confident": BAND_HIGH,
    "close_to_confident": BAND_MID_HIGH,
    "neutral": BAND_NEUTRAL,
    "unconfident": BAND_MID_LOW,
    "doubtful": BAND_LOW,
}


def normalize_band(value: Any) -> Optional[str]:
    """Any stamped band string — old or new — as the current label.

    EVERY READER GOES THROUGH HERE. Comparing the raw string is the bug this
    function exists to prevent: `services/label_quorum.py` string-matches the
    band to produce `confidence_labels.machine_value`, and an unmatched band
    there returns None, which is indistinguishable from "the machine had no
    opinion". A rename without this would not raise, would not log, and would
    not fail a test — it would silently empty the F2 active-learning signal for
    every historical row.

    `None` for anything unrecognised, which keeps honest absence honest: a
    band this module never wrote is not quietly coerced into a neighbour.
    """
    if not isinstance(value, str):
        return None
    label = value.strip()
    if label in BANDS:
        return label
    return _RETIRED_BAND_LABELS.get(label)


# Which stamped weightings may enter the RANKING. Only the current one.
#
# This guard prevents values produced under different calculations from being
# ranked against each other.
#
# Nothing re-stamps history — attach_voice_confidence runs at record time only
# — so after a _VERSION bump the older stamps must be BACKFILLED
# (scripts/backfill_voice_confidence.py) or sit out until they are. Sitting out
# is the safe half of the trade: power_score reads a missing term as 0.0 and an
# unstamped piece is never penalised against a stamped one (tested), whereas a
# wrong-signed term actively moves picks.
#
# Adding an old version back is an assertion that it is COMPARABLE to the
# current one. Never do it to recover coverage — run the backfill instead.
_RANKABLE_VERSIONS = frozenset({_VERSION})

# Raw metric keys the composite reads. The readout's `features` block renames
# three of them (build_readout_features) — normalize_features folds both
# spellings onto these, because best_presentation reads `metrics` while the
# readout path hands over `features`.
CONFIDENCE_FEATURES = (
    "f0_sd", "dynamic_db", "f0_mean", "wpm",
    "pause_ratio", "pause_ms", "f0_mid_end_delta", "intensity_envelope",
)

_FEATURE_ALIASES = {
    "speech_rate": "wpm",
    "loudness_range": "dynamic_db",
    "mean_pause": "pause_ms",
}

# ── The seven cues ────────────────────────────────────────────────────────
# (cue_name, [(feature, sign), ...], weight). A cue spanning two features
# averages the z of whichever are present, so PAUSING counts once whether the
# blob carries pause_ratio, pause_ms, or both — the spec's "pause_ms OR
# pause_ratio", not double weight for one construct.
#
# WEIGHTS ARE PROVISIONAL-LITERATURE-TILTED, NOT CALIBRATED. The spec says
# start equal and tilt toward the Tier-A cues if you must; we tilt mildly
# (f0_sd + dynamic_db + pausing = 0.56 of the mass) because those three are the
# ones our own extraction measures most reliably. There is intentionally NO
# machinery here to tune them on data — they are constants, full stop. Tune
# later on a SEPARATE set from whatever the composite is evaluated on.
_CUES: list[tuple[str, list[tuple[str, float]], float]] = [
    ("pitch_range",      [("f0_sd", +1.0)],                          0.18),
    ("loudness_range",   [("dynamic_db", +1.0)],                     0.20),
    ("pausing",          [("pause_ratio", -1.0), ("pause_ms", -1.0)], 0.18),
    ("mean_pitch",       [("f0_mean", -1.0)],                        0.13),
    ("speech_rate",      [("wpm", +1.0)],                            0.13),
    ("terminal_contour", [("f0_mid_end_delta", +1.0)],               0.09),
    ("energy_frontload", [("intensity_envelope", -1.0)],             0.09),
]
# (weights sum to 1.0)


def confidence_cues() -> tuple[tuple[str, list[tuple[str, float]], float], ...]:
    """The one universal ordered cue contract used by qualitative evidence."""
    return tuple(_CUES)

# Below this many measurable cues the read is noise, not signal → None.
_MIN_CUES = 3

# Weighted-z magnitude that stays in the NEUTRAL band. The paper shows a real
# "close-to-confident" middle; without this every clip gets pushed to a pole.
_DEAD_ZONE = 0.25

# tanh scale on the post-dead-zone magnitude: a weighted-mean z of ~1.5
# (solidly atypical for this speaker) lands ~0.85.
_SQUASH_SCALE = 1.0

# Baseline resolution floors — aligned with services/acoustic_baseline.py and
# services/delivery_stars.py so both speak about the speaker's own norm on the
# same terms.
_BASELINE_MAX_SESSIONS = 5
_BASELINE_MIN_SAMPLES = 8
_MIN_PIECES_WITHIN_TAKE = 6

def ranking_enabled() -> bool:
    """Does the composite enter power_score? ``VOICE_CONFIDENCE_RANKING_ENABLED``,
    default OFF — the founder spec gates shipping on anchoring the composite
    against blinded human ratings. Computation/persistence is NOT gated by this
    (capture-first, so the validation sample can be drawn)."""
    return (os.getenv("VOICE_CONFIDENCE_RANKING_ENABLED") or "0") \
        .strip().lower() in ("1", "true", "yes")


def enabled() -> bool:
    """Kill-switch for computing + persisting the read at record time. Default
    ON (it is pure arithmetic over metrics we already have — no LLM, no extra
    audio pass). Set VOICE_CONFIDENCE_ENABLED=0 as a live-loop safety valve."""
    return (os.getenv("VOICE_CONFIDENCE_ENABLED") or "1") \
        .strip().lower() not in ("0", "false", "no")


def normalize_features(d: Any) -> dict:
    """Fold either metrics spelling (raw or readout-features) onto the
    canonical CONFIDENCE_FEATURES keys, dropping non-numeric and bool."""
    out: dict = {}
    if not isinstance(d, dict):
        return out
    for k, v in d.items():
        key = _FEATURE_ALIASES.get(k, k)
        if key in CONFIDENCE_FEATURES \
                and isinstance(v, (int, float)) and not isinstance(v, bool):
            out[key] = float(v)
    return out


def feature_stats(metric_dicts: Any, *, min_samples: int) -> Optional[dict]:
    """{feature: (mean, sd)} over a pool of metric dicts (either spelling),
    keeping features with >= min_samples values and non-zero spread. None when
    nothing clears the bar. Pure."""
    cols: dict = {f: [] for f in CONFIDENCE_FEATURES}
    for m in (metric_dicts or []):
        for f, v in normalize_features(m).items():
            cols[f].append(v)
    out: dict = {}
    for f, vals in cols.items():
        if len(vals) < min_samples:
            continue
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        sd = math.sqrt(var)
        if sd > 0:
            out[f] = (mean, sd)
    return out or None


def resolve_confidence_baseline(
    user_id: Any, current_piece_metrics: Any, *, database=None,
) -> tuple[Optional[dict], str]:
    """The speaker's own reference: cross-take history first, else this take's
    own pieces once there are >= 6 usable ones, else None (silent).

    Returns ``(baseline, kind)`` where kind is "user" | "take" | "none" — the
    kind rides the stamped blob so a later reader can tell a cross-take read
    from a within-take one. Mirrors delivery_stars.resolve_delivery_baseline.
    Best-effort; never raises."""
    try:
        if user_id:
            if database is None:
                from services.db import db as database
            stats = feature_stats(_history_metrics(database, user_id),
                                  min_samples=_BASELINE_MIN_SAMPLES)
            if stats:
                return stats, "user"
        return _within_take_baseline(current_piece_metrics)
    except Exception as e:
        logger.warning("voice_confidence: baseline resolve failed: %s", e)
        return None, "none"


def _history_metrics(database: Any, user_id: Any) -> list:
    """The metric blobs of the speaker's recent Takes' pieces; [] when the
    history cannot be read."""
    hist: list = []
    try:
        from services.parallel import run_in_parallel
        sessions = database.takes.v2_list_user_lab_sessions(
            str(user_id), limit=_BASELINE_MAX_SESSIONS) or []
        sids = [sid for sid in (str(s.get("id") or "") for s in sessions)
                if sid]
        # One read per Take, at once rather than one after another on the
        # speaker's wait (2026-11-05); joined in the list's order, so the
        # pool and every sum over it are the loop's.
        for rows in run_in_parallel(*[
                (lambda sid=sid: database.get_snippets_by_session(sid))
                for sid in sids]):
            for snip in (rows or []):
                m = snip.get("metrics")
                if isinstance(m, dict):
                    hist.append(m)
    except Exception:
        hist = []
    return hist


def _within_take_baseline(current_piece_metrics: Any) -> tuple[Optional[dict], str]:
    """This Take's own pieces as the reference once there are enough usable
    ones, else ``(None, "none")``."""
    usable = [m for m in (current_piece_metrics or [])
              if isinstance(m, dict) and normalize_features(m)]
    if len(usable) >= _MIN_PIECES_WITHIN_TAKE:
        stats = feature_stats(usable, min_samples=_MIN_PIECES_WITHIN_TAKE)
        if stats:
            return stats, "take"
    return None, "none"


def confidence_z(piece_metrics: Any, baseline: Optional[dict]) -> Optional[tuple]:
    """The raw weighted-z composite for ONE piece, BEFORE the dead zone.

    Returns ``(z_sum, cues_present)`` or None when fewer than _MIN_CUES cues
    are measurable. The sum is RENORMALIZED by the weight actually present, so
    a piece carrying 4 of 7 cues sits on the same scale as one carrying all 7
    — without that, a partial blob is systematically dragged toward neutral and
    would read as "close-to-confident" purely because features were missing.

    Every speaker uses the same fixed cue contract. Pure."""
    if not baseline:
        return None
    feats = normalize_features(piece_metrics)
    if not feats:
        return None

    total = 0.0
    weight_present = 0.0
    cues_present = 0
    for _name, members, weight in _CUES:
        zs = []
        for feature, sign in members:
            v = feats.get(feature)
            base = baseline.get(feature)
            if v is None or not base:
                continue
            mean, sd = base
            if not sd:
                continue
            zs.append(sign * (v - mean) / sd)
        if not zs:
            continue
        total += weight * (sum(zs) / len(zs))
        weight_present += weight
        cues_present += 1

    if cues_present < _MIN_CUES or weight_present <= 0:
        return None
    return total / weight_present, cues_present


def to_spectrum(z_sum: float) -> float:
    """Weighted z -> the [-1, 1] spectrum value, with the NEUTRAL DEAD ZONE.

    The dead zone is subtracted from the MAGNITUDE (not a hard clamp), so the
    curve leaves neutral continuously instead of jumping — a clip just outside
    the band reads as barely-leaning, which is what "close-to-confident" means.
    Everything inside the band is exactly 0.0."""
    magnitude = max(0.0, abs(float(z_sum)) - _DEAD_ZONE)
    if magnitude <= 0.0:
        return 0.0
    return round(math.copysign(math.tanh(_SQUASH_SCALE * magnitude), z_sum), 3)


def band(value: Any) -> Optional[str]:
    """The internal 5-point DELIVERY-SIGNAL label for a scale position.

    It names where the acoustic cue cluster sits, never what the speaker is:
    `delivery_signal_low` means the cues are at their least marked end, not
    that anyone was doubtful. See the label block above for why.

    AC-9: for the validation harness and logs ONLY. This is a VERDICT; it must
    never reach a user payload (fence-tested)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    v = float(value)
    if v == 0.0:
        return BAND_NEUTRAL
    if v >= 0.5:
        return BAND_HIGH
    if v > 0.0:
        return BAND_MID_HIGH
    if v > -0.5:
        return BAND_MID_LOW
    return BAND_LOW


def read_for_piece(piece_metrics: Any, baseline: Optional[dict],
                   baseline_kind: str = "user") -> Optional[dict]:
    """The stamped blob for ONE piece, or None when unmeasurable::

        {"score": float in [-1, 1],   # + / - ends of the delivery-signal
                                      #   scale, 0 the neutral dead zone
         "band": str,                 # internal label (never surfaced);
                                      #   read it through normalize_band
         "baseline": "user" | "take",
         "cues": int,                 # how many of the 7 were measurable
         "version": "voice-confidence-universal-v3"}

    Pure. None is an HONEST ABSENCE (no baseline, too few cues) — never a
    fake-neutral 0.0, which would be indistinguishable from a real middling
    read and would quietly enter the ranking as one."""
    result = confidence_z(piece_metrics, baseline)
    if result is None:
        return None
    z_sum, cues = result
    score = to_spectrum(z_sum)
    return {
        "score": score,
        "band": band(score),
        "baseline": baseline_kind if baseline_kind in ("user", "take") else "take",
        "cues": cues,
        "version": _VERSION,
    }


def attach_voice_confidence(pieces: list, *, baseline: Optional[dict] = None,
                            baseline_kind: str = "user") -> None:
    """Stamp ``metrics["voice_confidence"]`` on every piece dict, in place.

    ``pieces`` = the record-time piece dicts (each with a "metrics" dict). A
    piece with no metrics, or too few measurable cues, gets NOTHING stamped —
    downstream then passes None to power_score, which is a no-op. Never raises."""
    try:
        if not baseline:
            return
        for p in (pieces or []):
            if not isinstance(p, dict):
                continue
            m = p.get("metrics")
            if not isinstance(m, dict) or not m:
                continue
            read = read_for_piece(m, baseline, baseline_kind)
            if read is not None:
                m["voice_confidence"] = read
    except Exception as e:
        logger.warning("voice_confidence: attach failed (non-fatal): %s", e)


def stamped_score(metrics: Any) -> Optional[float]:
    """This piece's stamped composite in [-1, 1], or None. NOT FLAG-GATED.

    None when the piece was never stamped (older takes), when the stamp came
    from a SUPERSEDED WEIGHTING (see _RANKABLE_VERSIONS — a score produced by
    weights we no longer use is not comparable to one produced by the current
    ones), or when the blob is malformed.

    THE FLAG IS DELIBERATELY NOT CHECKED HERE, and the split matters.
    ``VOICE_CONFIDENCE_RANKING_ENABLED`` asks one question — "is the machine
    fallback trusted for RANKING yet" (SPEC §7.3) — and ranking is not the only
    consumer. services/moment_confidence.py routes the star lane off this read
    and must keep working while that validation gate is closed, because the
    alternative is a surface that goes dark. Callers that mean "ranking" want
    ``rank_term``; callers that mean "what did we measure" want this.
    """
    if not isinstance(metrics, dict):
        return None
    read = metrics.get("voice_confidence")
    if not isinstance(read, dict):
        return None
    if read.get("version") not in _RANKABLE_VERSIONS:
        return None
    v = read.get("score")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return None


def rank_term(metrics: Any) -> Optional[float]:
    """The value to hand power_score's ``machine_confidence`` kwarg — the
    stamped score, or None.

    None whenever the ranking flag is OFF, on top of every reason
    ``stamped_score`` returns None. None is power_score's documented no-op, so
    the ranking is byte-for-byte unchanged until the flag is flipped (SPEC
    §7.3: with it off, an unlabelled clip contributes 0 for confidence)."""
    if not ranking_enabled():
        return None
    return stamped_score(metrics)

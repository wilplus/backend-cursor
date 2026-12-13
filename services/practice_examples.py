"""N799. Compare passages for listening only. Never change the N780 retry reference."""
import logging
import math
import re

from services import speaker_normal
from services.take_error_match import _suites

log = logging.getLogger(__name__)


def _pick(database, take_id, excluded):
    try:
        pick = speaker_normal.steady_row(database, take_id, excluded=excluded) or {}
        answer = pick.get("answer")
        if not answer and speaker_normal.automatic_steady() and speaker_normal.agreement_holds(database):
            answer = pick.get("steadier")
        if answer in ("a", "b"):
            return next((str(c["snippet_id"]) for c in pick["candidates"] if c["label"] == answer), None)
    except Exception:
        log.warning("No usable steady example", exc_info=True)
    return None


def _overlap(a, b):
    return a["start_ms"] < b["end_ms"] and b["start_ms"] < a["end_ms"]


def _profile(row, vocal):
    words = re.findall(r"\w+", row["words"].casefold())
    duration = row["end_ms"] - row["start_ms"]
    level = vocal.get("loudness_mean_db")
    hnr = vocal.get("hnr_db")
    if len(words) < 2 or duration < 600:
        return None
    if not all(type(v) in (float, int) and math.isfinite(v) for v in (level, hnr)):
        return None
    if hnr < 3:
        return None
    return set(words), duration, len(words) / duration, level


def _cost(source, other):
    words, duration, pace, level = source
    tokens, length, rate, loudness = other
    # Provisional comparability limits. A large mismatch is never rescued by shared words.
    time_ratio = max(duration, length) / min(duration, length)
    rate_ratio = max(pace, rate) / min(pace, rate)
    gap = abs(level - loudness)
    if time_ratio > 1.6 or rate_ratio > 1.5 or gap > 6:
        return None
    return 1 - len(words & tokens) / len(words | tokens) + time_ratio - 1 + rate_ratio - 1 + gap / 12


def attach(database, take_id, rows, labels, snippets, suggestions):
    """Same Take only. A missing suggestion never constitutes steady evidence."""
    skipped = {key for key, label in labels.items() if label.get("trembling") == "skip"}
    picked = _pick(database, take_id, skipped)
    suites = _suites(snippets)
    sources, pool, excluded = [], [], []
    for row in rows:
        key = row["id"]
        answer = (labels.get(key) or {}).get("trembling")
        if answer in ("no", "skip"):
            row["listenOnly"] = True
            # A skip beats a stored steady pick and an automatic suggestion.
            if answer == "no":
                pool.append(row)
            else:
                excluded.append(row)
        elif answer == "yes" or key in suggestions:
            sources.append(row)
        elif key == picked:
            pool.append(row)
    if not sources or not pool:
        return
    profiles = {r["id"]: _profile(r, suites.get(r["id"], {}).get("vocal") or {}) for r in rows}
    blocked = sources + excluded
    free = [r for r in pool if profiles[r["id"]] and not any(_overlap(r, s) for s in blocked)]
    for row in sources:
        profile = profiles[row["id"]]
        if not profile:
            continue
        choices = []
        for candidate in free:
            key = candidate["id"]
            cost = _cost(profile, profiles[key])
            if cost is not None:
                choices.append((cost, key != picked, candidate["start_ms"], key, candidate))
        if choices:
            best = min(choices, key=lambda x: x[:-1])[-1]
            row["example"] = {"startMs": best["start_ms"], "endMs": best["end_ms"], "words": best["words"]}

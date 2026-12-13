"""Private vv-fragment-1 adapter for the existing intervention check (N797)."""
import logging
import math
import re

import numpy as np

from services import ai_page, cause_picker_vv, intervention_picker_vv as ladder
from services import speaker_normal, vv_baseline, vv_suite

VERSION = "vv-fragment-1"
log = logging.getLogger(__name__)


def cues(pcm, start, end):
    """Same VV families on both slices. Provisional 250 ms, HNR and clipping gates."""
    if pcm is None or start < 0 or end > len(pcm) / 16000:
        return {}, "audio_missing"
    signal = pcm[round(start * 16000):round(end * 16000)]
    if len(signal) < 4000:
        return {}, "short"
    if not np.isfinite(signal).all() or np.mean(abs(signal) >= .999) > .02:
        return {}, "clipped"
    try:
        import parselmouth
        sound = parselmouth.Sound(signal, 16000)
        raw = {**vv_suite._pitch(sound), **vv_suite._voice_quality(sound), **vv_suite._loudness(sound)}
    except Exception:
        log.warning("Practice VV unavailable", exc_info=True)
        return {}, "vv_unavailable"
    clean = {k: raw[k] for k in vv_baseline.TREMBLE_CUES if finite(raw.get(k))}
    if clean.get("hnr_db", -1) < 3 or "pitch_mean_st" not in clean:
        return {}, "weak_voicing"
    return clean, None


def finite(x):
    return isinstance(x, (float, int)) and not isinstance(x, bool) and math.isfinite(x)


def distances(original, retry, ref):
    """Mean absolute deviation in personal spread units, identical cue set."""
    target, scale = (ref or {}).get("target", {}), (ref or {}).get("spread", {})
    keys = [k for k in vv_baseline.TREMBLE_CUES
            if all(finite(d.get(k)) for d in (original, retry, target, scale)) and scale[k] > 0]
    if len(keys) < 3:
        return None
    def distance(values):
        return sum(abs(values[k] - target[k]) / scale[k] for k in keys) / len(keys)
    return {"before": distance(original), "after": distance(retry), "spread": 1.0, "keys": keys}


def source(db, take):
    """Decode and obtain the reference once per moment. Never persist PCM."""
    uid, tid = str(take["user_id"]), str(take["id"])
    audio = ai_page._recording(db, take)
    ref = audio.get("audio_url") or audio.get("storage_path")
    pcm = None
    try:
        if ref:
            pcm = vv_suite._recording_pcm(ref)
    except Exception:
        log.warning("Practice original unavailable", exc_info=True)
    try:
        reference = vv_baseline.tremble_reference(db, uid, tid)
    except Exception:
        log.warning("Practice reference unavailable", exc_info=True)
        reference = None
    return pcm, speaker_normal._pauses(pcm), reference


def snapshot(db, take, facts, words, *, original_source=None):
    uid, tid = str(take["user_id"]), str(take["id"])
    pcm, pauses, reference = original_source or source(db, take)
    start, end = facts["start_ms"] / 1000, facts["end_ms"] / 1000
    original, reason = cues(pcm, start, end)
    spot = {"start": start, "end": end}
    measured = cause_picker_vv.measure(spot, words, pauses, spot=spot,
                                      language=cause_picker_vv._language(take))
    normal = {}
    try:
        for key in set(ladder._GAP_MEASURE.values()):
            normal[key] = vv_baseline.usual(db, uid, key, take_id=tid, leave_out=[spot])
    except Exception:
        log.warning("Practice reference unavailable", exc_info=True)
    if facts.get("infer"):
        try:
            picker_normal = cause_picker_vv.read_normal(db, uid, tid, measured, leave_out=[spot])
            decision = cause_picker_vv.suggest(spot, measured, picker_normal,
                                               cause_picker_vv._take_number(take),
                                               cause_picker_vv.plan_before(db, take))
            facts["suggestion"] = decision.get("suggestion")
        except Exception:
            log.warning("Practice cause unavailable", exc_info=True)
    return {"original": original, "reason": reason, "reference": reference, "normal": normal,
            "before": {**measured["search"], **measured["hard_word"]}}


def refresh_reference(db, take, row):
    """Refresh the private comparison, never the received instruction or original audio."""
    saved = row["payload"]
    parts = saved.get("parts") or [row]
    if not any((part["payload"].get("reference") or {}).get("source") for part in parts):
        return row
    try:
        current = vv_baseline.tremble_reference(db, str(take["user_id"]), str(take["id"]))
    except Exception:
        log.warning("Practice comparison unavailable", exc_info=True)
        current = None
    if "parts" in saved:
        updated = [{**p, "payload": {**p["payload"], "reference": current}} for p in parts]
        return {**row, "payload": {**saved, "parts": updated}}
    return {**row, "payload": {**saved, "reference": current}}


def tokens(text):
    return re.findall(r"\w+(?:['’]\w+)*", text.casefold())


def align(words, lines):
    """Accept a unique complete occurrence of the original or issued wording."""
    have = [tokens(w["word"]) for w in words]
    if any(len(part) != 1 for part in have):
        return None
    flat = [part[0] for part in have]
    hits = set()
    for line in lines:
        want = tokens(line)
        if want:
            hits.update((i, i + len(want)) for i in range(len(flat) - len(want) + 1)
                        if flat[i:i + len(want)] == want)
    # A shorter wording nested inside the original is the same occurrence.
    hits = [(i, j) for i, j in hits if not any(a <= i and j <= b and (a, b) != (i, j) for a, b in hits)]
    if len(hits) != 1:
        return None
    i, j = hits[0]
    if any(w["start"] < 0 or w["end"] <= w["start"] or
           (n and w["start"] < words[n-1]["end"] - .05) for n, w in enumerate(words)):
        return None
    return i, j


def split_words(scoped, draft, pauses):
    split = re.search(r"[.!?]+\s+", draft)
    cut = len(tokens(draft[:split.start()])) if split else 0
    if not 0 < cut < len(scoped):
        return scoped, "missing_split"
    boundary = scoped[cut]["start"]
    # Supply the checker only the requested, acoustically verified boundary.
    scoped = [{**w, "word": w["word"].rstrip(".!?…")} for w in scoped]
    if any(boundary - .15 <= b <= boundary + .05 for a, b in pauses):
        scoped[cut-1]["word"] += "."
    return scoped, None


def replacement_line(row, facts, original, draft):
    replacement = ""
    if row["did_it_means"] == "new_word_in_old_out":
        old, new = facts.get("old_word"), facts.get("easier_word")
        if old and new and tokens(new) and ladder._find_line([{"word": draft}], new) is not None:
            replacement = re.sub(r"\b" + re.escape(old) + r"\b", lambda _: new, original, flags=re.I)
    return replacement


def hard_target(saved, words, i, j):
    old = saved["before"].get("word")
    single = align(words[i:j], [old or ""])
    if not single:
        return "", [], "hard_word_missing"
    return old, words[max(0, i+single[0]-1):i+single[1]], None


def _occurrence(row, words, original, draft, replacement):
    facts = row["facts"]
    hit = align(words, [original, draft, replacement])
    # When a repeated phrase has an exact, complete surrounding transcript,
    # the original word offsets disambiguate its occurrence. Never guess.
    if row.get("context") and facts.get("indices") and not row.get("isolated"):
        context = tokens(row["context"])
        expected = tokens(original)
        if expected and sum(context[i:i + len(expected)] == expected for i in range(len(context))) > 1:
            hit = None
        first, last = facts["indices"]
        bounds = align(words, [row["context"]])
        if bounds:
            i, j = bounds[0] + first, bounds[0] + last
            if j <= bounds[1] and tokens(original) == [tokens(w["word"])[0] for w in words[i:j]]:
                hit = i, j
    return hit


def _instruction_window(row, words, i, j, draft, replacement, pauses):
    rule, saved = row["did_it_means"], row["payload"]
    start = words[i]["start"]
    unavailable = None
    target = " ".join(w["word"] for w in words[i:j])
    scoped = words[:j]
    if ladder._find_line(scoped, target) != i:
        scoped = words[max(0, i - 1):j]
        if ladder._find_line(scoped, target) != min(i, 1):
            unavailable = "ambiguous_lead_in"
    if rule == "pause_before_target":
        pauses = [(a, b) for a, b in pauses if start - .15 <= b <= start + .05]
    if rule in ("hesitation_within_usual", "pause_before_target") and not i:
        unavailable = "missing_lead_in"
    if rule == "new_word_in_old_out" and not replacement:
        unavailable = "missing_replacement"
    if draft:
        scoped = words[i:j]
        if tokens(draft) == tokens(row["facts"]["target_line"]) and rule != "split_with_sentence_end":
            unavailable = "unchanged_draft"
    if rule == "split_with_sentence_end":
        scoped, unavailable = split_words(scoped, draft, pauses)
    if rule == "slower_and_no_filler":
        target, scoped, unavailable = hard_target(saved, words, i, j)
    return target, scoped, pauses, unavailable


def evaluate(row, words, pcm, *, retry_pauses=None):
    facts, saved = row["facts"], row["payload"]
    original = facts["target_line"]
    draft = row["text"] if row["support"] == "rephrase" else ""
    replacement = replacement_line(row, facts, original, draft)
    hit = _occurrence(row, words, original, draft, replacement)
    retry, reason, target, pauses, scoped = {}, "ambiguous_or_missing", "", [], []
    rule = row["did_it_means"]
    unavailable = None
    if hit:
        i, j = hit
        start, end = words[i]["start"], words[j-1]["end"]
        # Map clipped edge words proportionally, never use neighbouring fragments.
        left = start + facts["left"] * (words[i]["end"] - start)
        right = end - facts["right"] * (end - words[j-1]["start"])
        retry, reason = cues(pcm, left, right)
        pauses = retry_pauses if retry_pauses is not None else speaker_normal._pauses(pcm)
        target, scoped, pauses, unavailable = _instruction_window(row, words, i, j, draft, replacement, pauses)
    reference = distances(saved["original"], retry, saved["reference"])
    result = ladder.check(scoped, target=target, support=row["support"], did_it_means=rule,
                          normal=saved["normal"], pauses=pauses, reference=reference,
                          drafted=draft, before=saved["before"], old_word=facts.get("old_word", ""),
                          new_word=facts.get("easier_word", ""), noisy=bool(unavailable or reason in ("short", "weak_voicing", "clipped", "audio_missing")))
    evidence = {"version": VERSION, "before": saved["original"], "after": retry, "distance": reference,
                "indices": list(hit) if hit else None,
                "measures": result["measures"], "rule": rule, "instruction": row["text"],
                "window": [left, right] if hit else None,
                "voice_unknown": (reason or saved["reason"] or "insufficient_reference") if not reference else None,
                "instruction_unknown": (reason or unavailable or "insufficient_rule_evidence")
                if result["did_it"] == "cant_tell" else None}
    return result, evidence

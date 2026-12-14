"""Pin and check private Option B offers. No speaker messages, memory or training."""
from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

from services import ai_page, intervention_fragments as reviews, intervention_picker_vv as picker
from services import practice_vv as vv
from services.refusal import Refusal


def _word_change(line: str, final: str) -> dict:
    """Only claim a specific substitution when the surrounding words establish it."""
    old, new = vv.tokens(line), vv.tokens(final)
    if not old or not new or old == new:
        return {}
    while old and new and old[0] == new[0]:
        old.pop(0)
        new.pop(0)
    while old and new and old[-1] == new[-1]:
        old.pop()
        new.pop()
    if len(old) != 1 or not new:
        return {}
    return {"old_word": old[0], "easier_word": " ".join(new)}


def _pause_offset(line: str, instruction: str) -> int | None:
    """Resolve the approved before/after prompts only when the boundary is unique."""
    words = vv.tokens(line)
    note = vv.tokens(instruction)
    marks = [i for i, word in enumerate(note) if word in ("before", "after")]
    if not marks:
        return 0 if {"pause", "breath", "breathe"} & set(note) else None
    if len(marks) != 1:
        return None
    i = marks[0]
    after, anchor = note[i] == "after", note[i+1:]
    if not after and anchor[:2] in (["this", "line"], ["the", "line"], ["this", "phrase"]):
        return 0
    if anchor[:5] == ["the", "day", "of", "the", "week"]:
        names = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
        hits = [n for n, word in enumerate(words) if word in names]
        width = 1
    else:
        phrase = re.search(r"""(?:before|after)\s+["'“‘](.+?)["'”’](?=\W|$)""", instruction, re.I)
        if phrase:
            anchor = vv.tokens(phrase[1])
        elif len(anchor) != 1:
            return None
        width = len(anchor)
        hits = [n for n in range(len(words)) if width and words[n:n+width] == anchor]
    if len(hits) != 1:
        return None
    at = hits[0] + (width if after else 0)
    return at if at < len(words) else None


def _rule(part: dict, facts: dict) -> str:
    cause, kind = part["cause"], part["kind"]
    if cause == "breath_and_pause" and kind == "coaching":
        offset = _pause_offset(facts["target_line"], part["comment"])
        if offset is None:
            return "unlocated_pause"
        facts["pause_offset"] = offset
    if cause == "hard_word" and kind == "rephrase":
        facts.update(_word_change(facts["target_line"], part["comment"]))
    for step in picker.steps_for(cause, facts, picker.PHASES_ON):
        if step["support"] == kind:
            return step["did_it"]
    # A hand-written full replacement is checkable as wording only.
    return "simpler_wording" if kind == "rephrase" else "unknown"


def _target(db: Any, take: dict, part: dict, context: list[dict], words: list[dict], source: tuple) -> dict:
    a, b = part["start_ms"], part["end_ms"]
    indices = [i for i, w in enumerate(context) if a < w["end_ms"] and w["start_ms"] < b]
    line = " ".join(context[i]["text"] for i in indices)
    facts = {"start_ms": a, "end_ms": b, "target_line": line, "left": 0., "right": 0.}
    if indices:
        first, last = context[indices[0]], context[indices[-1]]
        facts.update(
            left=max(0, a-first["start_ms"]) / (first["end_ms"]-first["start_ms"]),
            right=max(0, last["end_ms"]-b) / (last["end_ms"]-last["start_ms"]),
            start_ms=max(a, first["start_ms"]), end_ms=min(b, last["end_ms"]),
        )
    return {
        "fragment_id": part["id"], "start_ms": a, "end_ms": b, "cause": part["cause"],
        "intervention_id": part["intervention_id"], "proposal_id": (part["proposal"] or {}).get("proposal_id"),
        "indices": indices, "facts": facts, "did_it_means": _rule(part, facts),
        "payload": vv.snapshot(db, take, facts, words, original_source=source),
    }


def _instructions(parts: list[dict]) -> dict:
    """Use the validated IDs from this saved moment. Only the instruction is shared."""
    return {p["intervention_id"]: {"support": p["kind"], "text": p["comment"]} for p in parts}


def pin_offer(db: Any, founder: str, take_id: str, moment_id: str, rules: str, *,
              fragment_id: str | None = None) -> dict:
    """Freeze one complete review and its checks before a hypothetical delivery.

    The default playback scope is the whole moment. A single chosen fragment
    still carries its moment context. This private operation sends nothing.
    """
    take, moment = reviews._scope(db, founder, take_id, moment_id, rules)
    review = reviews._review(db, moment, founder)
    parts = [part for part in review["fragments"]
             if part.get("kind") in ("coaching", "rephrase") and part["cause"] in picker.CAUSES
             and (fragment_id is None or part["id"] == fragment_id)]
    if not parts:
        raise Refusal("NOT_READY", None, 409)
    whole = review if fragment_id is None else None
    reviews._allowed(db, take_id, moment_id, parts, whole=whole)
    instructions = _instructions(parts)
    words = reviews._words_for_take(db, take_id)
    context = [w for w in words if review["start_ms"] < w["end_ms"] and w["start_ms"] < review["end_ms"]]
    seconds = picker._seconds(words)
    source = vv.source(db, take)
    targets = [_target(db, take, p, context, seconds, source) for p in parts]
    offer = {
        "offer_id": uuid4().hex, "take_id": take_id, "moment_id": moment_id, "rules_version": rules,
        "label_id": review["label_id"], "check_version": vv.VERSION, "fragment_id": fragment_id,
        "start_ms": review["start_ms"], "end_ms": review["end_ms"], "instructions": instructions,
        "fragments": [_address(t) for t in targets],
    }
    reviews._allowed(db, take_id, moment_id, parts, whole=whole)
    reviews._keep(db, take, moment_id, "offer:" + offer["offer_id"], "support", {
        "founder": founder, "offer": offer, "targets": targets,
        "context": [w["text"] for w in context],
    })
    return offer


def _address(target: dict) -> dict:
    return {k: target[k] for k in ("fragment_id", "start_ms", "end_ms", "intervention_id", "proposal_id")}


def _lines(target: dict) -> list[str]:
    lines = [target["facts"]["target_line"]]
    if target["support"] == "rephrase":
        lines.append(target["text"])
    return lines


def _context_hits(context: list[str], targets: list[dict], words: list[dict]) -> list | None:
    """Map positions in a full retry, including an issued replacement of different length."""
    if not all(len(vv.tokens(w)) == 1 for w in context):
        return None
    original = vv.align(words, [" ".join(context)])
    if original:
        return [(original[0]+ids[0], original[0]+ids[-1]+1) if ids else None
                for ids in (t["indices"] for t in targets)]
    if not any(t["support"] == "rephrase" for t in targets):
        return None
    prefix: list[str] = []
    spans = []
    cursor = 0
    for target in targets:
        ids = target["indices"]
        if not ids or ids[0] < cursor:
            return None
        prefix.extend(context[cursor:ids[0]])
        start = len(prefix)
        prefix.extend(vv.tokens(_lines(target)[-1]))
        spans.append((start, len(prefix)))
        cursor = ids[-1]+1
    changed = vv.align(words, [" ".join(prefix + context[cursor:])])
    return [(changed[0]+a, changed[0]+b) for a, b in spans] if changed else None


def _partial_hit(target: dict, words: list[dict], context: list[str]) -> tuple | None:
    if not target["indices"]:
        return None
    hit = vv.align(words, _lines(target))
    if hit and context:
        # Even a skipped or unmarked neighbour can contain the same phrase.
        # Only an explicit fragment selection resolves that partial retry.
        phrase = vv.tokens(target["facts"]["target_line"])
        if sum(context[n:n+len(phrase)] == phrase for n in range(len(context))) != 1:
            return None
    return hit


def _windows(pinned: dict, targets: list[dict], words: list[dict]) -> list:
    """A partial occurrence may never stand in for two different targets."""
    context = pinned["context"]
    whole = _context_hits(context, targets, words)
    if whole is not None:
        return whole
    tokens = vv.tokens(" ".join(context)) if pinned["offer"]["fragment_id"] is None else []
    hits = [_partial_hit(t, words, tokens) for t in targets]
    conflicts: set[int] = set()
    for i, left in enumerate(hits):
        if left is None:
            continue
        for j, right in enumerate(hits[:i]):
            if right and left[0] < right[1] and right[0] < left[1]:
                conflicts.update((i, j))
    return [None if i in conflicts else hit for i, hit in enumerate(hits)]


def _scoped(target: dict, hit: tuple | None, words: list[dict]) -> list[dict]:
    if not hit:
        return []
    i, j = hit
    lines = _lines(target)
    # Preserve the lead-in when possible. A previous occurrence cannot
    # move either the instruction check or the voice check off this slice.
    for left in (0, max(0, i-1), i):
        if vv.align(words[left:j], lines) == (i-left, j-left):
            return words[left:j]
    return []


def _check_target(target: dict, scoped: list[dict], pcm: Any) -> tuple[dict, dict]:
    result, evidence = vv.evaluate(target, scoped, pcm)
    offset = target["facts"].get("pause_offset")
    if not offset or not evidence["window"]:
        return result, evidence
    # Keep VV's acoustic comparison over the full fragment. Only the
    # requested pause can move to a boundary inside that fragment.
    at = len(scoped) - len(vv.tokens(target["facts"]["target_line"])) + offset
    start = scoped[at]["start"]
    pauses = [(a, b) for a, b in vv.speaker_normal._pauses(pcm) if start - .15 <= b <= start + .05]
    result = picker.check(
        scoped, target=target["facts"]["target_line"], spot_at=start, support="coaching",
        did_it_means="pause_before_target", normal=target["payload"]["normal"],
        reference=evidence["distance"], pauses=pauses, noisy=not evidence["after"],
    )
    evidence.update(action_at=start, measures=result["measures"],
                    instruction_unknown="insufficient_rule_evidence" if result["did_it"] == "cant_tell" else None)
    return result, evidence


def _evaluate(pinned: dict, words: list[dict], pcm: Any) -> list[dict]:
    offer = pinned["offer"]
    targets = [{**t, **offer["instructions"][t["intervention_id"]]} for t in pinned["targets"]]
    if any(not vv.finite(w[k]) for w in words for k in ("start", "end")):
        words = []
    checks = []
    for target, hit in zip(targets, _windows(pinned, targets, words)):
        result, evidence = _check_target(target, _scoped(target, hit, words), pcm)
        checks.append({
            **_address(target), "support": target["support"], "evidence": evidence,
            **{k: result[k] for k in ("did_it", "steadier", "credited", "decision")},
        })
    return checks


def _replay(payload: dict, offer_id: str) -> dict:
    if payload["offer_id"] != offer_id:
        raise Refusal("RETRY_CONFLICT", None, 409)
    return payload


def _eligible(db: Any, offer: dict) -> None:
    reviews._allowed(db, offer["take_id"], offer["moment_id"], offer["fragments"],
                     whole=offer if offer["fragment_id"] is None else None)


def _with_current_reference(db: Any, take: dict, pinned: dict) -> dict:
    """A later Skip can remove a comparison sample. Never overwrite the original offer."""
    row = vv.refresh_reference(db, take, {"payload": {"parts": pinned["targets"]}})
    return {**pinned, "targets": row["payload"]["parts"]}


def check_retry(db: Any, founder: str, take_id: str, offer_id: str, retry_id: str, *,
                words: list[dict], pcm: Any, duration_ms: int) -> dict:
    """Recheck exclusions while keeping the original instruction and fragment bounds."""
    if not re.fullmatch(r"[a-f0-9]{32}", offer_id) or not re.fullmatch(r"[\w-]{1,128}", retry_id):
        raise Refusal("INVALID_RETRY", None, 400)
    take = ai_page._visible(db, take_id)
    if not take or str(take["id"]) != take_id:
        raise Refusal("NOT_FOUND", None, 404)
    event = reviews._event(db, take_id, "offer:" + offer_id)
    if not event or event["payload"]["founder"] != founder:
        raise Refusal("NOT_FOUND", None, 404)
    offer = event["payload"]["offer"]
    _eligible(db, offer)
    key = "retry:" + retry_id
    prior = reviews._event(db, take_id, key)
    if prior:
        return _replay(prior["payload"], offer_id)
    if not 0 < duration_ms <= 30_000 or (pcm is not None and len(pcm) > 30 * 16000):
        raise Refusal("TRY_TOO_LONG", None, 413)
    if offer["check_version"] != vv.VERSION:
        raise Refusal("CHECK_VERSION_UNAVAILABLE", None, 409)
    pinned = _with_current_reference(db, take, event["payload"])
    outcome = {k: offer[k] for k in ("take_id", "moment_id", "rules_version", "label_id", "offer_id",
                                     "check_version", "fragment_id")}
    outcome.update(retry_id=retry_id, fragments=_evaluate(pinned, picker._seconds(words), pcm))
    _eligible(db, offer)
    if _with_current_reference(db, take, pinned) != pinned:
        raise Refusal("NOT_READY", None, 409)
    saved = reviews._keep(db, take, offer["moment_id"], key, "check", outcome)
    return _replay(saved, offer_id)

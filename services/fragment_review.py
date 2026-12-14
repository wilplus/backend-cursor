"""Private founder-only fragment review. Nothing here publishes or promotes examples."""
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from services.chats import _rows, _table
from services.refusal import Refusal


def require(valid):
    if not valid:
        raise Refusal("INVALID_LABEL", None, 400)


def candidates(words: list[dict], moment: dict) -> list[dict]:
    """Phrase windows around pauses, repeated words or long words. No tremble prediction."""
    start, end = moment["start_ms"], moment["end_ms"]
    groups: list[list] = []
    for word in words:
        if not groups or (word["start_ms"] - groups[-1][-1]["end_ms"] >= 330
                          or groups[-1][-1]["text"].endswith((".", "!", "?"))
                          or word["end_ms"] - groups[-1][0]["start_ms"] > 3400):
            groups.append([])
        groups[-1].append(word)
    windows = []
    for group in groups:
        a, b = max(start, group[0]["start_ms"]), min(end, group[-1]["end_ms"])
        if b - a < 200:
            continue
        def weight(i):
            w = group[i]
            return (w["end_ms"] - w["start_ms"]
                    + (max(0, w["start_ms"] - group[i-1]["end_ms"]) if i else 0)
                    + (500 if i and w["text"].casefold() == group[i-1]["text"].casefold() else 0))
        windows.append((max(map(weight, range(len(group)))), a, b))
    best = sorted(windows, key=lambda x: (-x[0], x[1]))[:min(3, max(1, round((end-start)/5000)))]
    return [{"id": f"p{i}", "start_ms": a, "end_ms": b}
            for i, (_, a, b) in enumerate(sorted(best, key=lambda x: x[1]), 1)]


def begin(db: Any, table: str, take: str, moment: dict, founder: str, answer: str,
          words: list[dict], previous: dict | None, mark: Any = None) -> dict:
    require(answer in ("yes", "no"))
    def query(q):
        return q.eq("take_id", take).eq("moment_id", moment["id"]).eq("rules_version", moment["rules"])
    # Only the first atomic write can establish independence. No timed
    # candidates are computed or returned for either independent path.
    if mark is not None:
        require(answer == "yes" and isinstance(mark, dict))
        a, b = mark.get("start_ms"), mark.get("end_ms")
        require(type(a) is int and type(b) is int and moment["start_ms"] <= a <= b - 200
                and b <= moment["end_ms"])
        mark = {"id": str(uuid4()), "start_ms": a, "end_ms": b}
    independent = not previous and (answer == "no" or mark is not None)
    first = {"answer": previous["trembling"] if previous and previous["trembling"] != "skip" else answer,
             "prior_label": bool(previous), "reviewer": founder,
             "at": datetime.now(timezone.utc).isoformat(),
             "version": "independent-v1" if independent else "phrase-timing-v1",
             "ranges": [] if independent else candidates(words, moment)}
    if independent and mark:
        first["mark"] = mark
    # Atomic first writer wins, including two tabs or a request retried after a timeout.
    rows = _rows(query(_table(db, table).update({"first_review": first})).is_("first_review", "null"))
    if not rows:
        rows = _rows(query(_table(db, table).select("first_review")))
    if not rows or not rows[0].get("first_review"):
        raise Refusal("NOT_KEPT", None, 409)
    saved = rows[0]["first_review"]
    if str(saved["reviewer"]) != str(founder):
        raise Refusal("NOT_FOUND", None, 404)
    return {"answer": saved["answer"], "ranges": saved["ranges"], "words": words,
            **({"mark": saved["mark"]} if saved.get("mark") else {})}


def intervention(part: dict, raw: dict) -> None:
    """Keep the original writer draft on each fragment, even when final interventions match."""
    kind = raw.get("kind")
    if kind == "skip":
        require(not part["comment"] and not raw.get("intervention_id"))
        part["kind"] = "skip"
        return
    key, draft = raw.get("intervention_id"), raw.get("draft", "")
    require(part["cause"] != "can't tell" and kind in ("coaching", "rephrase") and part["comment"]
            and isinstance(key, str) and 0 < len(key.strip()) <= 80
            and isinstance(draft, str) and len(draft) <= 320 and chr(0) not in draft)
    part.update(kind=kind, intervention_id=key, draft=draft)


def group_interventions(parts: list[dict]) -> None:
    """Group matching final decisions within this moment, preserving fragment evidence."""
    supplied: dict[str, tuple] = {}
    canonical: dict[tuple, str] = {}
    for part in parts:
        require(part.get("kind") in ("coaching", "rephrase", "skip"))
        if part["kind"] == "skip":
            continue
        key = part["intervention_id"]
        stamp = tuple(part[k] for k in ("cause", "kind", "comment"))
        require(supplied.setdefault(key, stamp) == stamp)
        part["intervention_id"] = canonical.setdefault(stamp, key)


def evidence(first: dict | None, founder: str, body: dict, parts: list[dict]) -> dict | None:
    raw = body.get("review")
    if not first and raw is None:
        return None
    if not first or str(first["reviewer"]) != str(founder) or not isinstance(raw, dict):
        raise Refusal("INVALID_LABEL", None, 400)
    choices = raw.get("choices")
    if not isinstance(choices, dict):
        raise Refusal("INVALID_LABEL", None, 400)
    by_id = {p["id"]: p for p in parts}
    ranges = {x["id"]: x for x in first["ranges"]}
    require(choices.keys() <= ranges.keys())
    outcomes = []
    claimed = set()
    for key, window in ranges.items():
        choice = choices.get(key, "unseen")
        require(isinstance(choice, str))
        if choice in by_id:
            require(choice not in claimed)
            claimed.add(choice)
            changed = any(window[k] != by_id[choice][k] for k in ("start_ms", "end_ms"))
            outcomes.append({**window, "fragment_id": choice, "result": "adjusted" if changed else "accepted"})
        else:
            require(choice in ("reject", "skip", "unseen"))
            outcomes.append({**window, "result": choice})
    group_interventions(parts)
    # Copy only the receipt won by the database compare-and-set. Client
    # "review" fields, including any alleged timestamp or mark, cannot supply it.
    receipt = {}
    if first["version"] == "independent-v1" and not first["prior_label"] and not first["ranges"]:
        receipt = {"first_at": first["at"], "first_mark": first.get("mark")}
    return {**receipt, "initial": first["answer"], "prior_label": first["prior_label"],
            "version": first["version"], "assisted": bool(choices),
            "ranges": outcomes, "added": sorted(by_id.keys() - claimed),
            "complete": raw.get("complete") is True and all(
                x["result"] not in ("skip", "unseen") for x in outcomes)}


def prepare_checkpoint(body: dict) -> tuple[dict, dict[str, str]]:
    """Unlabeled ranges remain unknown. Reuse final bounds and sharing checks for this draft."""
    current, items = body.get("current"), body.get("fragments")
    if not isinstance(current, str) or not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise Refusal("INVALID_LABEL", None, 400)
    pending: dict[str, str] = {}
    normalized = []
    for part in items:
        if not isinstance(part, dict) or not isinstance(part.get("id"), str):
            raise Refusal("INVALID_LABEL", None, 400)
        key = part["id"]
        if not part.get("kind") or key == current:
            cause = part.get("cause")
            if cause not in ("", "breath_and_pause", "hard_word", "searching") or not isinstance(cause, str):
                raise Refusal("INVALID_LABEL", None, 400)
            pending[key] = cause
            part = {**part, "kind": "skip", "cause": cause or "can't tell",
                    "comment": "", "intervention_id": None}
        normalized.append(part)
    require(pending.get(current))
    return {**body, "fragments": normalized}, pending

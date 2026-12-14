"""Private Option B intervention proposals and review history.

A checkpoint can produce a draft for its current fragment only. The label
remains the single source for the reviewer's choice. Nothing in this module
publishes a message, counts a blind label, or exports a training example.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from services import ai_page, intervention_picker_vv as picker
from services.chats import _rows, _table
from services.real_take_reviews import _words
from services.refusal import Refusal
from services.snippet_tables import SNIPPETS_TABLE
from services.walk_voice import check as voice_check


def _identity(part: dict) -> tuple:
    return part["id"], part["start_ms"], part["end_ms"], part["cause"]


def _suggestion(part: dict) -> dict | None:
    """Use the phase-one ladder with the server's own words, never the submitted draft."""
    cause = part["cause"]
    if cause not in picker.CAUSES:
        return None
    line = (part.get("quote") or "").strip()
    helper = next((w for w in line.split() if picker._WORD.fullmatch(w.strip(".,!?"))), "")
    if cause == "searching" and not helper:
        return None  # The old sample helper is unrelated to this recording.
    facts = {"target_line": line, "helper": helper.strip(".,!?")}
    # This checkpoint has no verified easier word. Keep the ladder's
    # coaching-first choice for a hard word. The reviewer can still rephrase.
    cards = {}
    for card in picker.draft_cards(cause, facts):
        kind = card["kind"]
        if kind not in ("coaching", "rephrase"):
            continue
        text = card["text"]
        if kind == "rephrase" and (not line or text == line or text == picker.PLAIN_RETRY):
            continue
        if cause == "searching" and kind == "coaching" and facts["helper"] not in text:
            continue  # Never save the legacy sample word when the voice guard rejects a helper.
        if not voice_check(text):
            cards[kind] = text
    if not cards:
        return None
    first = next(iter(cards))
    return {"kind": first, "text": cards[first], "cards": cards,
            "writer_version": picker.WRITER_VERSION, "picker_version": picker.FRAGMENT_VERSION}


def _scope(db: Any, founder: str, take_id: str, moment_id: str, rules: str) -> tuple[dict, dict]:
    take = ai_page._visible(db, take_id)
    if not take or str(take["id"]) != take_id:
        raise Refusal("NOT_FOUND", None, 404)
    rows = _rows(_table(db, ai_page.MOMENTS).select("*").eq("take_id", take_id)
                 .eq("moment_id", moment_id).eq("rules_version", rules))
    if len(rows) != 1:
        raise Refusal("NOT_FOUND", None, 404)
    first = rows[0].get("first_review")
    if first is not None and first.get("reviewer") != founder:
        raise Refusal("NOT_FOUND", None, 404)
    return take, rows[0]


def _versions(db: Any, moment: dict, *, latest_only: bool = False) -> list[dict]:
    # The admin write response has no label id. Resolve the persisted version
    # here, including the same id tie-breaker as the queue.
    query = (_table(db, ai_page.TABLE).select("*")
             .eq("take_id", moment["take_id"]).eq("moment_id", moment["moment_id"])
             .eq("rules_version", moment["rules_version"]).order("labeled_at", desc=True).order("id", desc=True))
    return _rows(query.limit(1) if latest_only else query)


def _event(db: Any, take_id: str, key: str) -> dict | None:
    rows = picker._rows(db, picker._LADDER_TABLE, take_id=take_id, spot_id=key,
                        ladder_version=picker.FRAGMENT_VERSION)
    return rows[0] if rows else None


def _keep(db: Any, take: dict, moment_id: str, key: str, kind: str, payload: dict) -> dict:
    """One insert per immutable event. A concurrent duplicate reads the winner."""
    row: dict = {
        "take_id": str(take["id"]), "recording_id": take.get("recording_id"),
        "user_id": take.get("user_id"), "spot_id": key, "moment_id": moment_id,
        "ladder_version": picker.FRAGMENT_VERSION, "writer_version": picker.WRITER_VERSION,
        "kind": kind, "step": 0, "sent": False, "payload": payload,
    }
    if picker._insert_row(db, picker._LADDER_TABLE, row, "take_id,spot_id,kind,step,ladder_version"):
        return payload
    existing = _event(db, row["take_id"], key)
    if not existing or existing["moment_id"] != moment_id or existing["kind"] != kind:
        raise Refusal("NOT_KEPT", None, 409)
    return existing["payload"]


def _proposal_key(moment: dict, part: dict, base: str | None, founder: str) -> str:
    fields = [str(moment["take_id"]), moment["moment_id"], moment["rules_version"],
              founder, base, *_identity(part)]
    return "proposal:" + hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _words_for_take(db: Any, take_id: str) -> list[dict]:
    return _words(_rows(_table(db, SNIPPETS_TABLE).select("words").eq("session_id", take_id)))


def _allowed(db: Any, take_id: str, moment_id: str, parts: list[dict], *, whole: dict | None = None) -> dict:
    """Recheck N806 on the original Take, including overlaps and previously skipped IDs."""
    labels = ai_page._latest(db, take_id)
    excluded = ai_page.Exclusions(labels)
    if excluded.blocks(moment_id) or (whole and excluded.whole({
            "id": moment_id, "start_ms": whole["start_ms"], "end_ms": whole["end_ms"]})):
        raise Refusal("NOT_FOUND", None, 404)
    if any(excluded.blocks(p.get("fragment_id", p.get("id")), p["start_ms"], p["end_ms"]) for p in parts):
        raise Refusal("NOT_FOUND", None, 404)
    return labels.get(moment_id) or {}


def _confirmed(db: Any, moment: dict, founder: str, fragment_id: str) -> tuple[dict, str | None]:
    latest = _versions(db, moment, latest_only=True)
    label = latest[0] if latest else {}
    base = str(label["id"]) if label else None
    saved = moment.get("cause_checkpoint") or {}
    if moment.get("first_review") or saved:
        state = saved.get("state") or {}
        if (not moment.get("first_review") or state.get("current") != fragment_id
                or saved.get("base") != base):
            raise Refusal("STALE_CHECKPOINT", None, 409)
        parts = state["fragments"]
    else:
        # The N806 page saves a confirmed cause and bounds. It supplies neither
        # first-listen evidence nor a completed review of the proposed wording.
        if (label.get("labeled_by") != founder or label.get("trembling") != "yes"
                or label.get("fragment_review") is not None
                or any(label[k] != moment[k] for k in ("start_ms", "end_ms"))):
            raise Refusal("NOT_READY", None, 409)
        parts = label.get("fragments") or []
    part = next((p for p in parts if p["id"] == fragment_id), None)
    if not part:
        raise Refusal("NOT_FOUND", None, 404)
    current = _allowed(db, moment["take_id"], moment["moment_id"], [part])
    if not saved:
        if current.get("trembling") != "yes" or current.get("labeled_at") != label["labeled_at"]:
            raise Refusal("NOT_READY", None, 409)
        words = _words_for_take(db, moment["take_id"])
        line = " ".join(w["text"] for w in words
                        if part["start_ms"] < w["end_ms"] and w["start_ms"] < part["end_ms"])
        part = {**part, "quote": line[:500]}
    return part, base


def propose(db: Any, founder: str, take_id: str, moment_id: str, rules: str,
            fragment_id: str) -> dict | None:
    """Use only the founder's confirmed fragment, before presenting any editable text."""
    take, moment = _scope(db, founder, take_id, moment_id, rules)
    part, base = _confirmed(db, moment, founder, fragment_id)
    if part.get("kind") or part.get("cause") not in picker.CAUSES:
        return None
    key = _proposal_key(moment, part, base, founder)
    prior = _event(db, take_id, key)
    if prior:
        return prior["payload"]
    proposal = _suggestion(part)
    if not proposal:
        return None
    return _keep(db, take, moment_id, key, "support", {
        **proposal, "proposal_id": key, "base": base, "rules_version": rules,
        "fragment_id": fragment_id, "start_ms": part["start_ms"], "end_ms": part["end_ms"],
        "cause": part["cause"], "reviewer": founder,
    })


def _complete(row: dict) -> bool:
    return (row.get("fragment_review") or {}).get("complete") is True


def _validate_links(parts: list[dict]) -> None:
    """The admin groups on save. Validate one label without regrouping older reviews on read."""
    groups: dict[str, tuple] = {}
    for part in parts:
        key, kind = part.get("intervention_id"), part.get("kind")
        if kind == "skip" or part.get("cause") not in picker.CAUSES:
            if key:
                raise Refusal("INVALID_LABEL", None, 409)
            continue
        final = (part.get("comment") or "").strip()
        if kind not in ("coaching", "rephrase") or not key or not final:
            raise Refusal("INVALID_LABEL", None, 409)
        stamp = part["cause"], kind, final
        if groups.setdefault(key, stamp) != stamp:
            raise Refusal("INVALID_LABEL", None, 409)


def _part_history(part: dict, previous: dict | None, proposal: dict | None) -> dict:
    """A shared final instruction can have different drafts and edits at every fragment."""
    if not part.get("intervention_id"):
        return {**part, "previous": previous, "proposal": None, "correction": None}
    draft, final = part.get("draft", ""), part["comment"].strip()
    edited = bool(draft.strip()) and draft.strip() != final
    return {
        **part, "comment": final, "previous": previous, "proposal": proposal,
        "kind_changed": proposal["kind"] != part["kind"] if proposal else None,
        "correction": {"draft": draft, "final": final} if edited else None,
    }


def _prior(parts: list[dict]) -> dict[str, dict]:
    return {p["id"]: p for p in parts}


def _review(db: Any, moment: dict, founder: str) -> dict:
    if not moment.get("first_review"):
        raise Refusal("NOT_READY", None, 409)
    rows = _versions(db, moment)
    # A No removes this moment. An unfinished Yes cannot replace completed work.
    index = next((i for i, row in enumerate(rows) if row["trembling"] == "no" or _complete(row)), None)
    if index is None or rows[index]["trembling"] != "yes":
        raise Refusal("NOT_READY", None, 409)
    label = rows[index]
    if (label["labeled_by"] != founder or not label.get("fragments")
            or any(label[k] != moment[k] for k in ("start_ms", "end_ms"))):
        raise Refusal("NOT_READY", None, 409)
    earlier = rows[index+1:]
    previous = next((r for r in earlier if r["trembling"] == "no" or _complete(r)), {})
    if previous.get("labeled_by") != founder:
        previous = {}
    prior = _prior(previous.get("fragments") or [])
    parts = sorted(label["fragments"], key=lambda p: (p["start_ms"], p["end_ms"], p["id"]))
    _validate_links(parts)
    proposals = _originals(db, moment, label, earlier, parts)
    return {
        "take_id": str(label["take_id"]), "moment_id": label["moment_id"],
        "rules_version": label["rules_version"], "label_id": str(label["id"]),
        "previous_label_id": previous.get("id"), "start_ms": label["start_ms"], "end_ms": label["end_ms"],
        "first_review": moment["first_review"], "fragment_review": label["fragment_review"],
        "fragments": [_part_history(p, prior.get(p["id"]), proposals.get(p["id"])) for p in parts],
    }


def _originals(db: Any, moment: dict, label: dict, earlier: list[dict], parts: list[dict]) -> dict:
    """Carry a proposal through unchanged slices, never through deletion or retiming."""
    rows = _rows(_table(db, picker._LADDER_TABLE).select("spot_id,payload,created_at")
                 .eq("take_id", moment["take_id"]).eq("moment_id", moment["moment_id"])
                 .eq("ladder_version", picker.FRAGMENT_VERSION).like("spot_id", "proposal:%"))
    by_key = {r["spot_id"]: r for r in rows}
    pending = {p["id"]: p for p in parts if p.get("kind") != "skip"}
    found = {}
    for base in [*earlier, {}]:
        old = _prior(base.get("fragments") or [])
        for key, part in list(pending.items()):
            row = by_key.get(_proposal_key(moment, part, base.get("id"), moment["first_review"]["reviewer"]))
            if row and row["created_at"] <= label["labeled_at"]:
                found[key] = row["payload"]
                del pending[key]
            elif key not in old or _identity(old[key]) != _identity(part):
                del pending[key]
        if not pending:
            break
        label = base
    return found


def reviewed(db: Any, founder: str, take_id: str, moment_id: str, rules: str) -> dict:
    """Private, read-only view of the latest complete version and its edits."""
    _, moment = _scope(db, founder, take_id, moment_id, rules)
    return _review(db, moment, founder)

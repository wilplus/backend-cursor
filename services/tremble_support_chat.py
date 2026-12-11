"""The speaker's view of one written support. N782, N785.

The ladder decides. This module reads the row it stored and hands the chat
the sentence, the line before, the target line, and the offer. A measure, a
cause, and a decision stay on the row.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

from services.intervention_picker_vv import (
    AFTER_SKIP,
    OFFER_NOW,
    PHASES_ON,
    PLAIN_RETRY,
    SUPPORTS,
    UNCLEAR,
    _event_row,
    _insert_row,
    _judge,
    _load,
    _praise_text,
    _seconds,
    apply,
    guard,
    replay,
    speaker_line,
    steps_for,
)
from services.refusal import Refusal

_LADDER = "tremble_ladder_rows"
_CONFLICT = "take_id,spot_id,kind,step,ladder_version"
_CLOSED = ("left", "stopped", "ended")


def _facts(row: dict) -> dict:
    facts = row.get("facts")
    return facts if isinstance(facts, dict) else {}


def _view(row: Optional[dict]) -> Optional[dict]:
    """The fields the chat may show. Anything else stays on the row."""
    if not isinstance(row, dict) or not row.get("sent"):
        return None
    facts = _facts(row)
    target = str(facts.get("target_line") or "").strip()
    if not target:
        return None
    named = row.get("support")
    support = named if named in SUPPORTS else "plain_retry"
    text = speaker_line(row) or (PLAIN_RETRY if support == "plain_retry" else "")
    if not text:
        return None
    view = {
        "take_id": str(row.get("take_id") or ""),
        "moment_id": str(row.get("moment_id") or ""),
        "support": support,
        "text": text,
        "lead_in": str(facts.get("lead_in") or "").strip(),
        "target_line": target,
        "offer": str(row.get("offer") or "").strip() or OFFER_NOW,
        "after_skip": str(row.get("after_skip") or "").strip() or AFTER_SKIP,
    }
    guard(view)
    return view


def _supports(rows: list[dict], take_id: str) -> list[dict]:
    return [
        row for row in rows
        if row.get("kind") == "support" and row.get("sent") and str(row.get("take_id") or "") == str(take_id)
    ]


def _open_row(rows: list[dict], take_id: str) -> Optional[dict]:
    states = replay(rows)
    for row in reversed(_supports(rows, take_id)):
        state = states.get(str(row.get("spot_id") or "")) or {}
        if state.get("status") in _CLOSED:
            continue
        if state.get("awaiting") or int(state.get("skips") or 0) == 1:
            return row
    return None


def for_speaker(database: Any, user_id: str, take_id: str) -> dict:
    """One open support for this Take, or nothing."""
    row = _open_row(_load(database, user_id), take_id)
    view = _view(row)
    body = {"support": view} if view else {}
    guard(body)
    return body


def _step_count(state: dict) -> int:
    count = len(steps_for(str(state.get("cause") or UNCLEAR), state.get("facts") or {}, PHASES_ON))
    return count or 1


def note_skip(database: Any, user_id: str, take_id: str) -> dict:
    """A skip is not a failure. The same offer comes back once, then only the next-Take line."""
    rows = _load(database, user_id)
    states = replay(rows)
    for row in reversed(_supports(rows, take_id)):
        spot_id = str(row.get("spot_id") or "")
        state = dict(states.get(spot_id) or {})
        if state.get("status") in _CLOSED:
            continue
        if not state.get("awaiting") and int(state.get("skips") or 0) != 1:
            continue
        # One row per kind and step. replay() does not read the stored step,
        # so a second skip uses the next number and the ladder still counts two.
        skips_so_far = sum(1 for item in rows if item.get("spot_id") == spot_id and item.get("kind") == "skip")
        stored = _event_row(state, str(row.get("take_id") or take_id), None, str(user_id), kind="skip", sent=False)
        stored["step"] = skips_so_far
        kept = _insert_row(database, _LADDER, stored, _CONFLICT)
        nxt = apply(
            state, "skip", step_count=_step_count(state), take_id=str(row.get("take_id") or take_id),
            support=row.get("support"), sent=True,
        )
        again = kept and int(nxt.get("skips") or 0) == 1 and nxt.get("status") not in _CLOSED
        body: dict[str, Any] = {"text": str(row.get("after_skip") or "").strip() or AFTER_SKIP}
        view = _view(row) if again else None
        if view:
            body["support"] = view
        guard(body)
        return body
    return {}


def note_try(database: Any, user_id: str, take_id: str, words: list, *,
             reference: Optional[dict] = None, snippet_id: str = "") -> dict:
    """Judge the spoken try with the ladder's own check. Praise, or nothing."""
    rows = _load(database, user_id)
    states = replay(rows)
    spoken = _seconds(words)
    for row in reversed(_supports(rows, take_id)):
        state = states.get(str(row.get("spot_id") or "")) or {}
        if not state.get("awaiting"):
            continue
        moment = str(state.get("moment_id") or row.get("moment_id") or "")
        if snippet_id and moment and snippet_id != moment:
            continue
        try:
            outcome = _judge(state, spoken, None, None, reference, int(state.get("supports") or 0))
        except Exception:
            logger.warning("tremble try was not checked take=%s", take_id, exc_info=True)
            return {}
        praise = outcome.get("decision") == "praise"
        check = _event_row(
            state, str(row.get("take_id") or take_id), None, str(user_id),
            kind="check", decision=outcome.get("decision"), did_it=outcome.get("did_it"),
            steadier=outcome.get("steadier"), credited=bool(outcome.get("credited")),
            sampled=bool(outcome.get("sampled")),
            text=_praise_text(state) if praise else None,
            payload={"measures": outcome.get("measures") or {}},
        )
        _insert_row(database, _LADDER, check, _CONFLICT)
        if not praise:
            return {}
        body = {"support": "praise", "text": _praise_text(state)}
        try:
            guard(body)
        except Refusal:
            return {}
        return body if body["text"] else {}
    return {}

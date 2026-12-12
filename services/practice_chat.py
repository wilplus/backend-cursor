"""The speaker's limited chat: a Take's moments, Practice, and a try (N790, N793).

The moment picker lists the rows at once, shakiest first; a moment the
founder marked "no" leaves the list (N793). Practice uses the founder's
cause for the moment when there is one, else the cause picker's guess, and
the intervention picker's writer words the line (N790 item 4). A founder's
edit of that draft on dev wins over a fresh draft. A try of at most 30
seconds is read against the same baseline: steadier earns Praise, anything
else earns the next line of coaching, never "worse" (N790 item 5).

Nothing here reaches the speaker but the moment's words, its place in the
recording and Will's line: no cause, label, score, measure or decision
(Never rule 1, N788 item 3).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from services import ai_page, intervention_picker_vv as ladder
from services.refusal import Refusal
from services import tremble_detector

logger = logging.getLogger(__name__)

TRY_MAX_MS = 30_000
TRY_CLIP = "practice-try"
_LEAD_WORDS = 8
_CONFLICT = "take_id,spot_id,kind,step,ladder_version"
_CHAT_SUPPORTS = ("coaching", "rephrase", "plain_retry")


def moments(database: Any, user_id: str, take_id: str) -> dict:
    """The Take's moments, shakiest first, with their words and one playback address."""
    take = _own_take(database, user_id, take_id)
    kept = ai_page._ensure_moments(database, take)
    labels = ai_page._latest(database, str(take["id"]))
    kept = [moment for moment in kept if (labels.get(moment["id"]) or {}).get("trembling") != "no"]
    snippets, report = ai_page.picker_report(database, take)
    words = _take_words(snippets)
    strength = _strengths(report)
    kept.sort(key=lambda moment: (-strength.get(moment["id"], 0.0), moment["start_ms"], moment["id"]))
    kept = tremble_detector.order(kept, snippets)
    url, duration = ai_page._playback(database, take)
    payload = {
        "take_id": str(take["id"]),
        "playback": {"url": url, "duration_ms": duration},
        "moments": [
            {"id": moment["id"], "start_ms": moment["start_ms"], "end_ms": moment["end_ms"],
             "words": _line_of(words, moment)}
            for moment in kept
        ],
    }
    _speaker_safe(payload)
    return payload


def practice(database: Any, user_id: str, take_id: str, moment_id: str) -> dict:
    """Will's next line for this moment. Every tap gives the next step, without limit."""
    take, moment, facts = _moment_facts(database, user_id, take_id, moment_id)
    cause = _cause(database, str(take["id"]), moment["id"])
    rows = _rows(database, user_id, str(take["id"]), moment["id"])
    turn = sum(1 for row in rows if row.get("kind") == "support")
    steps = _steps(cause, facts)
    step = steps[turn % len(steps)]
    support = str(step["support"])
    text = _text(database, take, moment["id"], cause, support, facts, turn)
    row = _row(take, moment, cause, facts, kind="support", step=turn, support=support,
               did_it_means=str(step.get("did_it") or ""), text=text, sent=True, suitable=True)
    ladder._insert_row(database, ladder._LADDER_TABLE, row, _CONFLICT)
    if turn == 0:
        _keep_drafts(database, take, moment, cause, facts)
    payload = {"moment_id": moment["id"], "line": text}
    _speaker_safe(payload)
    return payload


def try_line(database: Any, user_id: str, take_id: str, moment_id: str, *,
             heard: str, words: list, suite: Optional[dict], duration_ms: Optional[int]) -> dict:
    """One try, already heard through the speaker's authorization. Praise or the next line."""
    if duration_ms is not None and int(duration_ms) > TRY_MAX_MS:
        raise Refusal("TRY_TOO_LONG", None, 413)
    take, moment, facts = _moment_facts(database, user_id, take_id, moment_id)
    cause = _cause(database, str(take["id"]), moment["id"])
    rows = _rows(database, user_id, str(take["id"]), moment["id"])
    tries = sum(1 for row in rows if row.get("kind") == "check")
    before, after = _scores(database, take, moment["id"], suite)
    steadier = ladder._steadier({"before": before, "after": after, "spread": 1.0})
    praise = steadier == "yes"
    text = _text(database, take, moment["id"], cause, "praise", facts, tries) if praise else None
    row = _row(take, moment, cause, facts, kind="check", step=tries,
               support="praise" if praise else None, text=text,
               decision="praise" if praise else "next_step", steadier=steadier,
               did_it="cant_tell", credited=praise,
               payload={"measures": {"before": before, "after": after}, "heard": str(heard or "")[:2000],
                        "words": ladder._seconds(words)[:400]})
    # A try that worked feeds the memory note (N788 item 4). The ladder's
    # "next step waits for the next Take" line is not true here, so a miss
    # is kept on the row only.
    if ladder._insert_row(database, ladder._LADDER_TABLE, row, _CONFLICT) and praise:
        ladder._remember(database, str(user_id), str(take["id"]), row)
    if not praise:
        text = practice(database, user_id, take_id, moment_id)["line"]
    payload = {"moment_id": moment["id"], "heard": str(heard or "").strip(), "line": text}
    _speaker_safe(payload)
    return payload


def _own_take(database: Any, user_id: str, take_id: str) -> dict:
    getter = getattr(database, "v2_get_session_by_id", None)
    take = getter(str(take_id)) if getter else None
    if not isinstance(take, dict) or not take.get("id") or str(take.get("user_id") or "") != str(user_id):
        raise Refusal("NOT_FOUND", None, 404)
    if (take.get("analysis_state") or "ready") != "ready":
        raise Refusal("NOT_READY", None, 409)
    return take


def _moment_facts(database: Any, user_id: str, take_id: str, moment_id: str) -> tuple[dict, dict, dict]:
    take = _own_take(database, user_id, take_id)
    kept = {moment["id"]: moment for moment in ai_page._ensure_moments(database, take)}
    moment = kept.get(str(moment_id or ""))
    label = ai_page._latest(database, str(take["id"])).get(str(moment_id or "")) or {}
    if moment is None or label.get("trembling") == "no":
        raise Refusal("NOT_FOUND", None, 404)
    words = _take_words(ai_page._snippets(database, take))
    inside = [word for word in words if moment["start_ms"] <= word["start_ms"] < moment["end_ms"]]
    lead = [word for word in words if word["end_ms"] <= moment["start_ms"]]
    facts = {
        "target_line": " ".join(word["text"] for word in inside).strip(),
        "lead_in": " ".join(word["text"] for word in lead[-_LEAD_WORDS:]).strip(),
        "first_word": not lead,
        "cause_passed": True,
    }
    return take, moment, facts


def _cause(database: Any, take_id: str, moment_id: str) -> str:
    """The founder's label wins; otherwise the cause picker's guess (N793)."""
    label = ai_page._latest(database, take_id).get(moment_id) or {}
    labelled = label.get("cause") if label.get("trembling") == "yes" else None
    guess = None
    try:
        from services.cause_picker_vv import for_training
        for row in for_training(database, take_id):
            if str(row.get("moment_id") or "") == moment_id and row.get("spot") == "tremble":
                guess = row.get("suggestion")
    except Exception:
        logger.warning("practice cause unreadable take=%s", take_id, exc_info=True)
    return ladder.cause_of(labelled, guess)


def _steps(cause: str, facts: dict) -> list[dict]:
    steps = [step for step in ladder.steps_for(cause, facts, ladder.PHASES_ON)
             if step["support"] in _CHAT_SUPPORTS]
    return steps or [{"support": "plain_retry", "did_it": "target_line_present"}]


def _text(database: Any, take: dict, moment_id: str, cause: str, support: str,
          facts: dict, turn: int) -> str:
    """The founder's edit, else the writer, else the ladder's own approved line."""
    if support == "plain_retry":
        return ladder.PLAIN_RETRY
    for row in ladder._draft_rows(database, str(take["id"]), moment_id, cause):
        if row.get("kind") == support and row.get("edited") and str(row.get("text") or "").strip():
            return str(row["text"]).strip()
    choice = {"take_id": str(take["id"]), "spot_id": f"chat:{moment_id}:{turn}",
              "cause": cause, "facts": facts, "support": support}
    written = ladder._write_support(database, choice, support).get(support)
    return written or ladder._line(cause, support, facts)


def _keep_drafts(database: Any, take: dict, moment: dict, cause: str, facts: dict) -> None:
    """The admin's Rewrite cards for this moment, so the founder can correct the writer."""
    try:
        choice = {"cause": cause, "facts": facts, "moment_id": moment["id"],
                  "spot_id": _spot(moment["id"]), "sent": False}
        ladder._store_drafts(database, choice, str(take["id"]), take.get("recording_id"))
    except Exception:
        logger.warning("practice drafts not kept take=%s", take.get("id"), exc_info=True)


def _scores(database: Any, take: dict, moment_id: str, suite: Optional[dict]) -> tuple[Any, Any]:
    """The moment's picker score and the try's, read against one baseline."""
    if not isinstance(suite, dict):
        return None, None
    try:
        _, report = ai_page.picker_report(database, take, {TRY_CLIP: suite})
    except Exception:
        logger.warning("practice try not scored take=%s", take.get("id"), exc_info=True)
        return None, None
    found = _strengths(report)
    before = found.get(moment_id)
    if before is None:
        return None, None
    return before, found.get(TRY_CLIP, 0.0)


def _strengths(report: dict) -> dict[str, float]:
    raw = report.get("suggestions") if isinstance(report, dict) else None
    out: dict[str, float] = {}
    for clip, found in (raw if isinstance(raw, dict) else {}).items():
        try:
            out[str(clip)] = float((found or {}).get("score") or 0.0)
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def _take_words(snippets: list[dict]) -> list[dict]:
    from services.real_take_reviews import _words
    return list(_words(snippets))


def _line_of(words: list[dict], moment: dict) -> str:
    return " ".join(word["text"] for word in words
                    if moment["start_ms"] <= word["start_ms"] < moment["end_ms"]).strip()


def _spot(moment_id: str) -> str:
    return f"chat:{moment_id}"


def _rows(database: Any, user_id: str, take_id: str, moment_id: str) -> list[dict]:
    spot = _spot(moment_id)
    return [row for row in ladder._load(database, str(user_id))
            if row.get("ladder_version") == ladder.PRACTICE_VERSION
            and str(row.get("take_id") or "") == take_id and row.get("spot_id") == spot]


def _row(take: dict, moment: dict, cause: str, facts: dict, **fields: Any) -> dict:
    recording = take.get("recording_id")
    return {
        "take_id": str(take["id"]), "recording_id": str(recording) if recording else None,
        "user_id": str(take.get("user_id") or ""), "spot_id": _spot(moment["id"]),
        "moment_id": moment["id"], "cause": cause, "spot_at": moment["start_ms"] / 1000,
        "facts": facts, "ladder_version": ladder.PRACTICE_VERSION,
        "writer_version": ladder.WRITER_VERSION, "control": False, "sampled": False,
        **fields,
    }


def _speaker_safe(payload: dict) -> None:
    ladder.guard(payload)
    ai_page._blind(payload)

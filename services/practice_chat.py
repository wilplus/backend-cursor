"""The speaker's limited chat: a Take's moments, Practice, and a try (N790, N793).

The moment picker lists the rows at once, shakiest first; confirmed steady and
skipped passages remain available for listening (N799, N804). Practice uses the founder's
cause for the moment when there is one, else the cause picker's guess, and
the intervention picker's writer words the line (N790 item 4). Private
edits stay in review until explicitly shared. A try of at most 30
seconds is read against the same baseline: steadier earns Praise, anything
else earns the next line of coaching, never "worse" (N790 item 5).

Nothing here reaches the speaker but the moment's words, its place in the
recording and Will's line: no cause, label, score, measure or decision
(Never rule 1, N788 item 3).
"""
from __future__ import annotations

import logging
from uuid import uuid4
from services import cause_picker_vv, practice_vv as vv
from typing import Any, Optional

from services import ai_page, intervention_picker_vv as ladder
from services.refusal import Refusal
from services import tremble_detector

logger = logging.getLogger(__name__)

TRY_MAX_MS = 30_000
_LEAD_WORDS = 8
_CONFLICT = "take_id,spot_id,kind,step,ladder_version"
_CHAT_SUPPORTS = ("coaching", "rephrase", "plain_retry")


def moments(database: Any, user_id: str, take_id: str) -> dict:
    """The Take's moments, shakiest first, with their words and one playback address."""
    take = _own_take(database, user_id, take_id)
    kept = ai_page._ensure_moments(database, take)
    labels = ai_page._latest(database, str(take["id"]))
    snippets, report = ai_page.picker_report(database, take)
    words = _take_words(snippets)
    strength = _strengths(report)
    kept.sort(key=lambda moment: (-strength.get(moment["id"], 0.0), moment["start_ms"], moment["id"]))
    kept = tremble_detector.order(kept, snippets)
    kept.sort(key=lambda m: ai_page.listen_only(labels.get(m["id"])))
    excluded = ai_page.Exclusions(labels, kept)
    read = getattr(database, "list_exercise_coach_requests_for_take", None)
    requests = read(str(take["id"])) if excluded.ids and read else {}
    url, duration = ai_page._playback(database, take)
    payload = {
        "take_id": str(take["id"]),
        "playback": {"url": url, "duration_ms": duration},
        "moments": [_listed(m, labels, words, excluded, database, take, snippets, requests) for m in kept],
    }
    from services.practice_examples import attach
    attach(database, take_id, payload["moments"], labels, snippets, strength)
    _speaker_safe(payload)
    return payload


def _listed(moment, labels, words, excluded, database, take, snippets, requests):
    mid = moment["id"]
    label = labels.get(mid) or {}
    blocked = ai_page.listen_only(label) or excluded.blocks(mid)
    partial = not blocked and excluded.whole(moment)
    if excluded.ids and not blocked:
        # Match the actual issued choices, including explicitly shared clips.
        from services.practice_moment import _targets as issued_targets
        parts = [{"id": key, "startMs": a, "endMs": b,
                  "words": " ".join(w["text"] for w in _inside(words, a, b))}
                 for a, b, key, *_ in issued_targets(database, take, moment, label, snippets, words, requests)]
    else:
        parts = [] if blocked else _choices(moment, label, words)
    eligible = [p for p in parts if not excluded.blocks(p["id"], p["startMs"], p["endMs"])]
    partial = partial or len(eligible) != len(parts)
    item = {"id": mid, "start_ms": moment["start_ms"], "end_ms": moment["end_ms"],
            "words": _line_of(words, moment), "fragments": eligible}
    if blocked or (partial and not eligible):
        item["listenOnly"] = True
    elif partial:
        item["fragmentOnly"] = True
    return item


def _targets(moment, label, words):
    """Reviewed range first. Other passages are practice choices, never labels."""
    if label.get("trembling") == "yes" and label.get("fragments"):
        from services.practice_moment import _reviewed_ranges
        reviewed_parts = _reviewed_ranges(label, moment)
        if reviewed_parts:
            yield from ((a, b) for a, b, *_ in reviewed_parts)
            return
    reviewed = ai_page._fragment(label, moment) if label.get("trembling") == "yes" else None
    if reviewed:
        yield reviewed
    for part in moment.get("fragments") or []:
        bounds = ai_page._fragment(part, moment)
        if bounds and bounds != reviewed:
            yield bounds
    if moment.get("fragments"):
        return
    if reviewed:
        # Keep the other passages available. Never reuse the reviewed cause on them.
        if moment["end_ms"] - moment["start_ms"] > 4000:
            for a, b in ((moment["start_ms"], reviewed[0]), (reviewed[1], moment["end_ms"])):
                rest = [w for w in words if a <= w["start_ms"] and w["end_ms"] <= b]
                if rest:
                    yield from _passages({"start_ms": rest[0]["start_ms"], "end_ms": rest[-1]["end_ms"]}, rest)
        return
    yield from _passages(moment, words)


def _passages(moment, words):
    inside = [w for w in words if moment["start_ms"] <= w["start_ms"] < moment["end_ms"]]
    if moment["end_ms"] - moment["start_ms"] <= 4000 or not inside:
        yield moment["start_ms"], moment["end_ms"]
        return
    start = inside[0]["start_ms"]
    for n, word in enumerate(inside):
        if n == len(inside)-1 or word["end_ms"] - start >= 3000 or word["text"].endswith((".", "!", "?")):
            yield start, min(word["end_ms"], moment["end_ms"])
            if n+1 < len(inside):
                start = inside[n+1]["start_ms"]


def _inside(words, a, b):
    return [w for w in words if a < w["end_ms"] and w["start_ms"] < b]


def _choices(moment, label, words):
    from services.practice_moment import _reviewed_ranges
    parts = _reviewed_ranges(label, moment)
    if parts:
        return [{"id": key, "startMs": a, "endMs": b,
                 "words": " ".join(w["text"] for w in _inside(words, a, b))}
                for a, b, key, *_ in parts]
    return [{"id": f"{moment['id']}~{a}-{b}", "startMs": a, "endMs": b,
             "words": " ".join(w["text"] for w in _inside(words, a, b))}
            for a, b in _targets(moment, label, words)
            if (a, b) != (moment["start_ms"], moment["end_ms"])]


def _instruction(database, take, cause, facts, turn):
    steps = _steps(cause, facts)
    step = steps[turn % len(steps)]
    support = step["support"]
    text = _text(database, take, facts["moment"], cause, support, facts, turn)
    if step["did_it"] == "new_word_in_old_out" and text == ladder._line(cause, support, facts):
        import re
        old, new = facts.get("old_word"), facts.get("easier_word")
        if old and new:
            text = re.sub(r"\b" + re.escape(old) + r"\b", lambda _: new, facts["target_line"], flags=re.I)
    return {"text": text, "support": support, "did_it_means": step["did_it"], "step": turn}


def practice(database: Any, user_id: str, take_id: str, moment_id: str, *, whole=False) -> dict:
    if whole:
        from services.practice_moment import issue
        take = _own_take(database, user_id, take_id)
        return issue(database, take, moment_id)
    take, moment, facts, cause, words = _moment_facts(database, user_id, take_id, moment_id)
    rows = _rows(database, user_id, take_id, moment["id"])
    saved = vv.snapshot(database, take, facts, words)
    if facts.get("infer"):
        cause = ladder.cause_of(None, facts.get("suggestion"))
        facts["cause_passed"] = cause != ladder.UNCLEAR
    turn = sum(row["kind"] == "support" and row["cause"] == cause
               and row["facts"].get("fragment") == facts["fragment"] for row in rows)
    key = uuid4().hex
    if cause == "hard_word" and not facts.get("infer"):
        facts["old_word"] = facts.get("old_word") or saved["before"].get("word")
        for draft in ladder._draft_rows(database, take_id, moment["id"], cause):
            if draft.get("kind") == "easier" and draft.get("edited"):
                facts["easier_word"] = draft.get("text")
    instruction = _instruction(database, take, cause, facts, turn)
    row = _row(take, moment, cause, facts, kind="support", sent=True, suitable=True,
               payload=saved, spot_id="support:"+key, **instruction)
    if not _save_turn(database, row):
        raise Refusal("NOT_READY", None, 409)
    if turn == 0 and not facts.get("infer"):
        _keep_drafts(database, take, moment, cause, facts)
    payload = {"moment_id": moment_id, "line": instruction["text"], "turn": key}
    _speaker_safe(payload)
    return payload


def _saved(database, user_id, take_id, spot):
    if getattr(database, "client", None) is not None:
        rows = ladder._rows(database, ladder._LADDER_TABLE, user_id=user_id, take_id=take_id,
                            spot_id=spot, ladder_version=ladder.PRACTICE_VERSION)
    else:
        rows = [r for r in ladder._load(database, user_id) if r["take_id"] == take_id
                and r["spot_id"] == spot and r["ladder_version"] == ladder.PRACTICE_VERSION]
    return next(iter(rows), None)


def prepare_try(database, user_id, take_id, moment_id, turn, retry, fragment=None):
    """Check ownership and replay completed requests before any provider work."""
    take = _own_take(database, user_id, take_id)
    def lookup(spot):
        return _saved(database, user_id, take_id, spot)
    row = lookup("support:"+turn) if len(turn) == 32 else None
    if not row:
        prior = lookup("retry:"+turn)
        if prior:
            row = {**prior, **prior["payload"]["next"], "payload": prior["payload"]["snapshot"]}
    if not row or row["facts"].get("choice") != moment_id:
        raise Refusal("NOT_READY", None, 409)
    _check_skip(database, take_id, row, fragment)
    if fragment is not None and not any(
        p["id"] == fragment for p in row["payload"].get("parts", [])
    ):
        raise Refusal("NOT_READY", None, 409)
    existing = lookup("retry:"+retry)
    if existing and existing["payload"].get("fragment") != fragment:
        raise Refusal("NOT_READY", None, 409)
    return take, row, _reply(existing, moment_id, turn, retry) if existing else None


def _check_skip(database, take_id, row, fragment=None, *, issuing=False):
    # A cached lesson cannot authorize an excluded target. Older turns have
    # only facts. New turns retain the exact interval for every instruction.
    labels = ai_page._latest(database, take_id)
    excluded = ai_page.Exclusions(labels)
    mid = row["moment_id"]
    facts = row.get("facts") or {}
    payload = row.get("payload") or {}
    parts = (payload.get("snapshot") or payload).get("parts", [])
    if excluded.blocks(mid) or excluded.blocks(
            facts.get("fragment"), facts.get("start_ms"), facts.get("end_ms")):
        raise Refusal("NOT_FOUND", None, 404)
    if any(excluded.blocks(p["id"], p["startMs"], p["endMs"]) for p in parts):
        raise Refusal("NOT_FOUND", None, 404)
    if parts and not (issuing and facts.get("fragment_only")) and fragment is None:
        if facts.get("fragment_only") or mid in excluded.partial or excluded.blocks(
                mid, facts.get("from_ms"), facts.get("to_ms")):
            raise Refusal("NOT_FOUND", None, 404)
        if excluded.ids and "from_ms" not in facts and mid in ai_page.skipped_ids(database, take_id):
            raise Refusal("NOT_FOUND", None, 404)


def _save_turn(database, row):
    # A model call may have taken several seconds since the first read.
    _check_skip(database, row["take_id"], row, row["payload"].get("fragment"), issuing=row["kind"] == "support")
    if row["kind"] == "check":
        snapshot = row["payload"]["snapshot"]
        take = {"user_id": row["user_id"], "id": row["take_id"]}
        if vv.refresh_reference(database, take, {"payload": snapshot})["payload"] != snapshot:
            raise Refusal("NOT_READY", None, 409)
    return ladder._insert_row(database, ladder._LADDER_TABLE, row, _CONFLICT)


def _reply(existing, moment_id, turn, retry):
    if not existing or existing["payload"]["turn"] != turn:
        raise Refusal("NOT_READY", None, 409)
    reply = {"moment_id": moment_id, "heard": existing["payload"]["heard"],
             "line": existing["text"], "turn": retry}
    if "focus" in existing["payload"]:
        reply["focus"] = existing["payload"]["focus"]
    _speaker_safe(reply)
    return reply


def try_line(database: Any, user_id: str, take_id: str, moment_id: str, *,
             heard: str, words: list, pcm, duration_ms: Optional[int], turn: str, retry: str,
             prepared=None, fragment=None) -> dict:
    if duration_ms is not None and int(duration_ms) > TRY_MAX_MS:
        raise Refusal("TRY_TOO_LONG", None, 413)
    take, row, replay = prepared or prepare_try(database, user_id, take_id, moment_id, turn, retry, fragment)
    if prepared:
        # The reviewer may have skipped this spot during transcription.
        _check_skip(database, take_id, row, fragment)
    if replay:
        return replay
    row = vv.refresh_reference(database, take, row)
    if "parts" in row["payload"]:
        from services.practice_moment import check_moment
        return check_moment(database, take, row, turn, retry, fragment, heard, ladder._seconds(words), pcm)
    facts, cause = row["facts"], row["cause"]
    spot = "retry:"+retry
    result, evidence = vv.evaluate(row, ladder._seconds(words), pcm)
    if result["steadier"] == "yes":
        text = (_text(database, take, row["moment_id"], cause, "praise", facts, row["step"])
                if result["credited"] and cause != ladder.UNCLEAR else "That line sounded steadier.")
        following = {k: row[k] for k in ("text", "support", "step", "did_it_means")}
    elif result["steadier"] == "cant_tell" and not result["line_found"]:
        # Leave the last instruction in force if we could not locate the line.
        following = {k: row[k] for k in ("text", "support", "step", "did_it_means")}
        text = ladder.PLAIN_RETRY
    else:
        following = _instruction(database, take, cause, facts, row["step"]+1)
        text = following["text"]
    moment = {"id": row["moment_id"], "start_ms": facts["start_ms"]}
    outcome = _row(take, moment, cause, facts, kind="check", spot_id=spot,
                   step=0, support=row["support"], text=text, did_it_means=row["did_it_means"],
                   payload={**evidence, "turn": turn, "next": following, "snapshot": row["payload"],
                            "heard": heard.strip()[:2000]},
                   **{k: result[k] for k in ("credited", "did_it", "steadier", "decision")})
    if _save_turn(database, outcome):
        existing = outcome
        if result["credited"]:
            ladder._remember(database, user_id, take_id, outcome)
    else:
        existing = _saved(database, user_id, take_id, spot)
    return _reply(existing, moment_id, turn, retry)


def _own_take(database: Any, user_id: str, take_id: str) -> dict:
    getter = getattr(database, "v2_get_session_by_id", None)
    take = getter(str(take_id)) if getter else None
    if not isinstance(take, dict) or not take.get("id") or str(take.get("user_id") or "") != str(user_id):
        raise Refusal("NOT_FOUND", None, 404)
    if take.get("source") == "training_import" or take.get("deleted_at"):
        raise Refusal("NOT_FOUND", None, 404)
    if (take.get("analysis_state") or "ready") != "ready":
        raise Refusal("NOT_READY", None, 409)
    return take


def _legacy_target(moment, label, words, requested, excluded):
    from services.practice_moment import _reviewed_ranges

    mid = moment["id"]
    ranges = list(_targets(moment, label, words))
    selected = next(((a, b) for a, b in ranges if not requested or requested == f"{a}-{b}"), None)
    if not selected:
        raise Refusal("NOT_FOUND", None, 404)
    a, b = selected
    part = next((p for p in moment.get("fragments") or [] if ai_page._fragment(p, moment) == selected), {})
    match = next((p for p in _reviewed_ranges(label, moment) if p[:2] == selected), None)
    key = match[2] if match else part.get("fragment_id") or f"{mid}:{a}-{b}"
    if excluded.blocks(mid) or excluded.blocks(key, a, b):
        raise Refusal("NOT_FOUND", None, 404)
    if match:
        label = {"trembling": "yes", "cause": match[4], "fragment_start_ms": a, "fragment_end_ms": b}
    return selected, part, label, key, ranges


def _moment_facts(database, user_id, take_id, choice):
    take = _own_take(database, user_id, take_id)
    mid, _, requested = choice.partition("~")
    kept = {m["id"]: m for m in ai_page._ensure_moments(database, take)}
    moment = kept.get(mid)
    labels = ai_page._latest(database, take_id)
    label = labels.get(mid) or {}
    if not moment or ai_page.listen_only(label):
        raise Refusal("NOT_FOUND", None, 404)
    words = _take_words(ai_page._snippets(database, take))
    excluded = ai_page.Exclusions(labels, kept.values())
    (a, b), part, label, key, ranges = _legacy_target(moment, label, words, requested, excluded)
    selected = a, b
    inside = _inside(words, a, b)
    lead = [w for w in words if w["end_ms"] <= a]
    reviewed = ai_page._fragment(label, moment)
    labelled = label.get("cause") if label.get("trembling") == "yes" and reviewed in (None, selected) else None
    guess = part.get("suggestion")
    if not labelled and not guess and len(ranges) == 1:
        guess = cause_picker_vv.prediction(database, take_id, mid)
    cause = ladder.cause_of(labelled, guess)
    facts = {"infer": not labelled and not guess and len(ranges) > 1,
             "moment": mid, "choice": choice, "fragment": key,
             "start_ms": a, "end_ms": b, "left": 0, "right": 0,
             "target_line": " ".join(w["text"] for w in inside),
             "helper": inside[0]["text"] if inside else "",
             "lead_in": " ".join(w["text"] for w in lead[-_LEAD_WORDS:]),
             "first_word": not lead, "cause_passed": cause != ladder.UNCLEAR,
             "old_word": part.get("old_word"), "easier_word": part.get("easier_word")}
    _trim(facts, inside, a, b)
    return take, {**moment, "start_ms": facts["start_ms"]}, facts, cause, ladder._seconds(words)


def _trim(facts, inside, a, b):
    if inside:
        first, last = inside[0], inside[-1]
        facts["left"] = max(0, a-first["start_ms"]) / max(1, first["end_ms"]-first["start_ms"])
        facts["right"] = max(0, last["end_ms"]-b) / max(1, last["end_ms"]-last["start_ms"])
        facts.update(start_ms=max(a, first["start_ms"]), end_ms=min(b, last["end_ms"]))


def _steps(cause: str, facts: dict) -> list[dict]:
    steps = [step for step in ladder.steps_for(cause, facts, ladder.PHASES_ON)
             if step["support"] in _CHAT_SUPPORTS]
    return steps or [{"support": "plain_retry", "did_it": "target_line_present"}]


def _writer_safe(text: str) -> bool:
    """Keep verdicts and private labels out of both coaching and praise."""
    blocked = {"worse", "worst", "score", "trembling", "ranking", "rank", "baseline", "cause",
               "hard_word", "breath_and_pause", "cant_tell", "searching"}
    return bool(text) and blocked.isdisjoint(vv.tokens(text))


def _text(database: Any, take: dict, moment_id: str, cause: str, support: str,
          facts: dict, turn: int) -> str:
    """Only newly written coaching or the approved fallback, even on older clients."""
    if support == "plain_retry":
        return ladder.PLAIN_RETRY
    spot = facts.get("fragment") or moment_id
    choice = {"take_id": str(take["id"]), "spot_id": f"chat:{moment_id}:{spot}:{turn}",
              "cause": cause, "facts": facts, "support": support}
    written = ladder._write_support(database, choice, support).get(support)
    if written and _writer_safe(written):
        return written
    if cause == "searching" and support == "coaching":
        helper = str(facts.get("helper") or "")
        if not helper or any(char.isdigit() for char in helper):
            return ladder.PLAIN_RETRY
    return ladder._line(cause, support, facts)


def _keep_drafts(database: Any, take: dict, moment: dict, cause: str, facts: dict) -> None:
    """The admin's Rewrite cards for this moment, so the founder can correct the writer."""
    try:
        choice = {"cause": cause, "facts": facts, "moment_id": moment["id"],
                  "spot_id": _spot(moment["id"]), "sent": False}
        ladder._store_drafts(database, choice, str(take["id"]), take.get("recording_id"))
    except Exception:
        logger.warning("practice drafts not kept take=%s", take.get("id"), exc_info=True)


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
    if getattr(database, "client", None) is not None:
        return ladder._rows(database, ladder._LADDER_TABLE, user_id=user_id, take_id=take_id,
                            moment_id=moment_id, kind="support", ladder_version=ladder.PRACTICE_VERSION)
    return [row for row in ladder._load(database, str(user_id))
            if row.get("ladder_version") == ladder.PRACTICE_VERSION
            and str(row.get("take_id") or "") == take_id and row.get("moment_id") == moment_id]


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
    cause_picker_vv.guard(payload)
    ladder.guard(payload)
    ai_page._blind(payload)

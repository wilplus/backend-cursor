"""The AI page: real recordings, every part of each one, and the founder's labels.

A Take is listed when the Waiting Room would accept it and its speaker holds
the training yes. An upload is listed once its analysis is ready. The moments
are kept when the recording becomes ready, and a recording that has none yet
is filled the first time it is opened. Every later read uses those rows.
The page never receives a score, a pattern, or a suggested cause. Skip excludes
a moment without adding a training label. Yes and No stay append-only.
The latest review wins.
"""
from __future__ import annotations

import logging
import math
from functools import partial
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from services import acted_examples, cause_picker_vv, fragment_review, moment_picker_vv, tremble_detector, vv_baseline
from services import pitch_review
from services.chats import _rows, _table
from services.pair_consent import take_holds_training_yes
from services.parallel import run_in_parallel
from services.real_take_reviews import _eligible, _snippet_window, _take_query, _words
from services.snippet_tables import SNIPPETS_TABLE
from services.refusal import Refusal
from services.take_error_match import _suites
from services.training_import_request import start_training_import

logger = logging.getLogger(__name__)

TABLE = "ai_page_labels"
REVIEWS = "ai_page_current_reviews"
MOMENTS = "ai_page_moments"
RULES = "vv-picker-2"
_CAUSE = {
    "breath/pause": "breath_and_pause",
    "hard word": "hard_word",
    "searching": "searching",
    "can't tell": "can't tell",
}
_CODES = frozenset(_CAUSE.values())
_HIDDEN = (
    "suggestion", "score", "cue", "pattern", "deviation", "rewrite",
    "measure", "normalisation", "baseline", "also_heard", "pulled",
    "breath_and_pause", "long_silence",
)
_PUBLIC = ("id", "title", "length_ms", "source", "labeled", "moments")


def recordings(database: Any) -> dict:
    """The recordings the page opens on. A still-processing upload is absent:
    the screen has no words for that state."""
    takes, uploads = run_in_parallel(lambda: _ready_takes(database), lambda: _ready_uploads(database))
    rows = [*takes, *uploads]
    rows.sort(key=lambda row: row["created_at"], reverse=True)
    pitch_review.schedule([row["id"] for row in rows
                           if row["moments"] > 1 and row["labeled"] < row["moments"]])
    payload = {"recordings": [{key: row[key] for key in _PUBLIC} for row in rows]}
    _blind(payload)
    return payload


def open_recording(database: Any, recording_id: str) -> dict:
    """One recording's trembling moments and a short playback address."""
    session = _visible(database, recording_id)
    if not session:
        raise Refusal("NOT_FOUND", None, 404)
    # Only after visibility is established. Read independent data together,
    # then perform any first-open writes on the request thread.
    take_id = str(session["id"])
    stored, labels, playback, picked = run_in_parallel(
        lambda: _moments(database, session),
        lambda: _latest(database, take_id),
        lambda: _playback(database, session),
        lambda: cause_picker_vv.stored_moment_ids(database, take_id),
    )
    url, duration = playback
    moments = stored or _build_moments(database, session, duration)
    if moments:
        _keep_causes(database, session, moments, picked)
        moments = pitch_review.review_order(take_id, moments)
    if not duration and _context_ms(session) is None:
        duration = max((moment["end_ms"] for moment in moments), default=0)
    excluded = Exclusions(labels, moments)
    payload = {
        "id": str(session["id"]),
        "playback": {"url": url, "duration_ms": duration},
        "moments": [_public_moment(moment, labels.get(moment["id"]), excluded) for moment in moments],
    }
    _blind(payload)
    return payload


def save_label(database: Any, founder_id: str, recording_id: str, body: Any) -> dict:
    """Record the founder's decision. Skip never fabricates a yes/no label."""
    session = _visible(database, recording_id)
    if not session or not isinstance(body, dict):
        raise Refusal("INVALID_LABEL", None, 400)
    moment = _moment(database, session, body.get("moment_id"))
    trembling = body.get("trembling")
    if body.get("action") == "listen":
        if not isinstance(trembling, str):
            raise Refusal("INVALID_LABEL", None, 400)
        take = str(session["id"])
        words = [w for w in _timings(database, take)
                 if w["start_ms"] < moment["end_ms"] and w["end_ms"] > moment["start_ms"]]
        return fragment_review.begin(database, MOMENTS, take, moment, founder_id, trembling,
                                     words, _latest(database, take).get(moment["id"]), body.get("mark"))
    if body.get("action") == "confirm_cause":
        return _keep_checkpoint(database, session, moment, founder_id, body)
    if "action" in body:
        raise Refusal("INVALID_LABEL", None, 400)
    return _finish_review(database, session, moment, founder_id, body)


def _finish_review(database: Any, session: dict, moment: dict, founder_id: str, body: dict) -> dict:
    trembling = body.get("trembling")
    first_review = moment.get("first_review")
    # An already-open fragment editor cannot silently undo a later moment Skip.
    if trembling != "skip" and ("review" in body or "fragments" in body) and body.get("replaces_skip") is not True:
        if (moment.get("skipped_at")
                and _latest(database, str(session["id"])).get(moment["id"], {}).get("trembling") == "skip"):
            raise Refusal("NOT_KEPT", None, 409)
    if trembling in ("no", "skip"):
        if (body.get("cause") not in (None, "") or body.get("fragment_start_ms") is not None
                or body.get("fragment_end_ms") is not None or body.get("fragments") is not None):
            raise Refusal("INVALID_LABEL", None, 400)
        if trembling == "skip":
            _skip(database, session, moment)
        else:
            review = fragment_review.evidence(first_review, founder_id, body, [])
            _insert(database, session, moment, founder_id, "no", None, None, review=review)
        return {"saved": True}
    if trembling != "yes":
        raise Refusal("INVALID_LABEL", None, 400)
    if "fragments" in body:
        # The released cause-only client still posts plain bounds. Never let it
        # bypass a first listen or replace an assisted review as a blind label.
        submitted = body["fragments"]
        if (not first_review and "review" not in body and isinstance(submitted, list)
                and all(isinstance(p, dict) and "comment" not in p for p in submitted)):
            parts = _review_parts(body, moment)
            first = parts[0]
            _insert(database, session, moment, founder_id, "yes", (first["start_ms"], first["end_ms"]),
                    first["cause"], parts)
            return {"saved": True}
        fragments = _review_fragments(database, session, moment, body)
        first = fragments[0]
        # Single-fragment clients can still read the earliest reviewed slice.
        review = fragment_review.evidence(first_review, founder_id, body, fragments)
        _insert(database, session, moment, founder_id, "yes",
                (first["start_ms"], first["end_ms"]), first["cause"], fragments, review)
        return {"saved": True, "fragments": fragments}
    if first_review or "review" in body:
        raise Refusal("INVALID_LABEL", None, 400)
    cause = _cause(body.get("cause"))
    fragment = _fragment(body, moment)
    if not cause or not fragment:
        raise Refusal("INVALID_LABEL", None, 400)
    _insert(database, session, moment, founder_id, "yes", fragment, cause)
    return {"saved": True}


def _review_parts(body: dict, moment: dict) -> list[dict]:
    raw = body.get("fragments")
    if not isinstance(raw, list) or not raw:
        raise Refusal("INVALID_LABEL", None, 400)
    seen: set[str] = set()
    parts = []
    for item in raw:
        if not isinstance(item, dict):
            raise Refusal("INVALID_LABEL", None, 400)
        key = item.get("id")
        cause = _cause(item.get("cause"))
        a, b = item.get("start_ms"), item.get("end_ms")
        if (not isinstance(key, str) or not key or len(key) > 128 or key.strip() != key or key in seen
                or not cause or type(a) is not int or type(b) is not int
                or not moment["start_ms"] <= a <= b - 200 or b > moment["end_ms"]):
            raise Refusal("INVALID_LABEL", None, 400)
        seen.add(key)
        parts.append({"id": key, "start_ms": a, "end_ms": b, "cause": cause})
    return sorted(parts, key=lambda p: (p["start_ms"], p["end_ms"], p["id"]))


def _keep_checkpoint(database: Any, session: dict, moment: dict, founder: str, body: dict) -> dict:
    """Save a confirmed cause before showing text. Unfinished work never counts as a label."""
    take = str(session["id"])
    first = moment.get("first_review")
    if not first or first["reviewer"] != founder:
        raise Refusal("INVALID_LABEL", None, 400)
    normalized, pending = fragment_review.prepare_checkpoint(body)
    parts = _review_fragments(database, session, moment, normalized)
    fragment_review.evidence(first, founder, normalized, parts)
    for part in parts:
        if part["id"] in pending:
            part.pop("kind")
            part["cause"] = pending[part["id"]]
    labels = _latest(database, take)
    latest = labels.get(moment["id"])
    state = {"fragments": parts, "current": body["current"], "single": body.get("single") is True,
             "choices": normalized["review"]["choices"]}
    stored = {"base": str(latest["id"]) if latest else None, "state": state}
    rows = _rows(_table(database, MOMENTS).update({"cause_checkpoint": stored})
                 .eq("take_id", take).eq("moment_id", moment["id"]).eq("rules_version", moment["rules"]))
    if not rows:
        raise Refusal("NOT_KEPT", None, 409)
    return {"saved": True, "checkpoint": _checkpoint_state(moment, state, Exclusions(labels))}


def _checkpoint_state(moment: dict, state: dict, excluded: Exclusions | None) -> dict:
    # A skipped overlap may still be marked by hand. Avoid requesting a
    # suggestion that the picker must refuse, including on a later reopen.
    current = next((p for p in state["fragments"] if p["id"] == state["current"]), None)
    if excluded and current and (excluded.blocks(moment["id"]) or
                                  excluded.blocks(current["id"], current["start_ms"], current["end_ms"])):
        return {**state, "can_propose": False}
    return state


def _valid_note(cause: str, note: str, body: dict) -> bool:
    if len(note.strip()) > 320 or chr(0) in note:
        return False
    return "review" in body or (bool(note.strip()) and cause != "can't tell")


def _review_fragments(database: Any, session: dict, moment: dict, body: dict) -> list[dict]:
    """Accept an entire edit atomically. Times are absolute to this Take."""
    items = body.get("fragments")
    if (not isinstance(items, list) or not 1 <= len(items) <= 100
            or any(key in body for key in ("cause", "fragment_start_ms", "fragment_end_ms"))):
        raise Refusal("INVALID_LABEL", None, 400)
    fragments: list[dict] = []
    ids: set[str] = set()
    bounds: set[tuple[int, int]] = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("comment"), str):
            raise Refusal("INVALID_LABEL", None, 400)
        key, note = item.get("id"), item["comment"]
        start, end = item.get("start_ms"), item.get("end_ms")
        cause = _cause(item.get("cause"))
        if (not isinstance(key, str) or key in ("reject", "skip", "unseen") or not key or key.strip() != key
                or len(key) > 128 or key in ids
                or type(start) is not int or type(end) is not int or (start, end) in bounds
                or not moment["start_ms"] <= start <= end - 200 or end > moment["end_ms"]
                or not cause or not _valid_note(cause, note, body)):
            raise Refusal("INVALID_LABEL", None, 400)
        ids.add(key)
        bounds.add((start, end))
        fragments.append({"id": key, "start_ms": start, "end_ms": end,
                          "cause": cause, "comment": note.strip()})
        if "review" in body:
            fragment_review.intervention(fragments[-1], item)
    _attach_quotes(database, str(session["id"]), fragments)
    return sorted(fragments, key=lambda x: (x["start_ms"], x["end_ms"], x["id"]))


def _timings(database: Any, take_id: str) -> list[dict]:
    try:
        return _words(_rows(_table(database, SNIPPETS_TABLE).select("words").eq("session_id", take_id)))
    except Exception:
        logger.info("Word timing unavailable for fragment comments", exc_info=True)
        return []


def _attach_quotes(database: Any, take_id: str, fragments: list[dict]) -> None:
    """Derive optional quotes only from the authorized recording, never from client text."""
    words = _timings(database, take_id)
    for part in fragments:
        text = " ".join(w["text"] for w in words
                        if w["start_ms"] < part["end_ms"] and w["end_ms"] > part["start_ms"])
        if text:
            part["quote"] = text[:500]


def _skip(database: Any, session: dict, moment: dict) -> None:
    # PostgreSQL casts 'now' to the same clock used for labeled_at (N804).
    saved = _rows(_table(database, MOMENTS).update({"skipped_at": "now"})
                  .eq("take_id", str(session["id"])).eq("moment_id", moment["id"])
                  .eq("rules_version", moment["rules"]))
    if not saved:
        raise Refusal("NOT_KEPT", None, 409)


def writer_cards(database: Any, recording_id: str, moment_id: Any, cause: Any) -> dict:
    """Will's stored drafts for one moment. Empty keeps the approved samples."""
    from services.intervention_picker_vv import cards

    session = _visible(database, recording_id)
    code = _cause(cause)
    if not session or not code or not moment_id:
        raise Refusal("NOT_A_CARD", None, 400)
    payload = {"cards": cards(database, str(session["id"]), str(moment_id), code)}
    _blind(payload)
    return payload


def save_writer_card(database: Any, founder_id: str, recording_id: str, body: Any) -> dict:
    """The card saves as the founder types, and on Next. The draft stays here."""
    from services.intervention_picker_vv import save_card

    session = _visible(database, recording_id)
    if not session or not isinstance(body, dict):
        raise Refusal("NOT_A_CARD", None, 400)
    code = _cause(body.get("cause"))
    kind = body.get("kind")
    if not code or not isinstance(kind, str) or not body.get("moment_id"):
        raise Refusal("NOT_A_CARD", None, 400)
    payload = save_card(
        database, founder_id=str(founder_id), take_id=str(session["id"]),
        owner_user_id=str(session.get("user_id") or ""), recording_id=str(session.get("recording_id") or ""),
        moment_id=str(body["moment_id"]), cause=code, kind=kind,
        text=str(body.get("text") or ""), commit=bool(body.get("commit")),
    )
    _blind(payload)
    return payload


def upload_speakers(database: Any, founder_id: str) -> list[dict]:
    """Only explicit identities from this founder's retained imports. Never infer from names."""
    found: dict[str, str] = {}
    offset = 0
    while True:
        rows = _rows(_table(database, "v2_sessions").select(
            "id,intake_context->admin_speaker,intake_context->>archived_at,recording_id,analysis_state")
            .eq("source", "training_import").eq("user_id", founder_id)
            .order("id").range(offset, offset + 199))
        for row in rows:
            person = row.get("admin_speaker")
            if (not row.get("archived_at") and row.get("recording_id") and row.get("analysis_state") != "failed"
                    and isinstance(person, dict) and isinstance(person.get("name"), str)
                    and isinstance(person.get("id"), str)):
                found[person["id"]] = person["name"]
        if len(rows) < 200:
            break
        offset += len(rows)
    people = [{"id": key, "name": name} for key, name in found.items()]
    return sorted(people, key=lambda p: (p["name"].casefold(), p["id"]))


def _upload_identity(database: Any, founder_id: str, form: Any) -> tuple[dict, str]:
    try:
        request_id = str(UUID(form.get("idempotency_key") or ""))
    except (ValueError, AttributeError, TypeError):
        raise Refusal("INVALID_UPLOAD_KEY", None, 400)
    name = " ".join((form.get("speaker_name") or "").split())
    key = form.get("speaker_id")
    if bool(key) == bool(name) or len(name) > 80 or chr(0) in name:
        raise Refusal("SPEAKER_REQUIRED", None, 400)
    # A new request gets a new identity even when another person has this name.
    # Retrying the same multipart request keeps both IDs stable.
    token = f"willab/admin-upload/{founder_id}/{request_id}"
    session = str(uuid5(NAMESPACE_URL, token))
    if name:
        return {"id": str(uuid5(NAMESPACE_URL, token + "/speaker")), "name": name}, session
    for person in upload_speakers(database, founder_id):
        if person["id"] == key:
            return person, session
    raise Refusal("UNKNOWN_SPEAKER", None, 400)


def begin_upload(database: Any, founder_id: str, audio_file: Any, form: Any) -> tuple[dict, int]:
    """One file through the existing training import. The language is the
    founder's own, already on the profile. The file name is the topic."""
    if audio_file is None or not getattr(audio_file, "filename", None):
        raise Refusal("AUDIO_REJECTED", None, 422)
    language = _profile_language(database, founder_id)
    if not language:
        raise Refusal("LANGUAGE_REQUIRED", None, 400)
    speaker, session = _upload_identity(database, founder_id, form)
    return start_training_import(
        database, audio_file, {}, uploader_id=founder_id, admin_speaker=speaker, admin_session=session,
        topic=str(audio_file.filename), language=language,
    )


def _ready_takes(database: Any) -> list[dict]:
    raw = _rows(_take_query(database).order("created_at", desc=True).order("id").limit(200))
    eligible = _eligible(database, raw)
    # Keep the final consent recheck, once per speaker, even on a large page.
    first: dict[str, str] = {}
    for take in eligible:
        if take.get("principal"):
            first.setdefault(take["principal"], take["id"])
    answers = run_in_parallel(*(
        partial(take_holds_training_yes, database, take_id)
        for take_id in first.values()
    ))
    approved = {owner for owner, yes in zip(first, answers) if yes}
    chosen = [take for take in eligible if take.get("principal") in approved]
    return _with_counts(database, chosen, "internal", _take_title)


def _ready_uploads(database: Any) -> list[dict]:
    lister = getattr(getattr(database, "takes", None), "list_training_import_sessions", None)
    if lister is None:
        return []
    try:
        sessions = lister(limit=200) or []
    except Exception as error:
        logger.warning("ai page uploads unreadable: %s", error, exc_info=True)
        return []
    chosen = []
    for session in sessions:
        if not isinstance(session, dict):
            continue
        if (session.get("analysis_state") or "ready") != "ready":
            continue
        raw_context = session.get("intake_context")
        context = raw_context if isinstance(raw_context, dict) else {}
        if context.get("archived_at"):
            continue
        title = str(context.get("topic") or "").strip()
        if not title or not session.get("id"):
            continue
        chosen.append({**session, "intake_context": context, "_title": title})
    return _with_counts(database, chosen, "external", lambda take: take["_title"])


def _with_counts(database: Any, takes: list[dict], source: str, title_of: Any) -> list[dict]:
    """Fetch counts and any missing durations together, only for eligible recordings."""
    if not takes:
        return []
    ids = [str(take["id"]) for take in takes]
    moments_read, reviews_read, stored = run_in_parallel(
        lambda: _count_rows(database, MOMENTS, ids),
        lambda: _count_rows(database, REVIEWS, ids),
        lambda: _recording_rows(database, takes),
    )
    tallies = _tallies(ids, moments_read, reviews_read)
    rows = []
    for take in takes:
        moments, labeled, end = tallies.get(str(take["id"]), (0, 0, 0))
        rows.append({
            "id": str(take["id"]),
            "title": title_of(take),
            "length_ms": _listed_length(take, end, stored),
            "source": source,
            "labeled": labeled,
            "moments": moments,
            "created_at": str(take.get("created_at") or ""),
        })
    return rows


def _count_rows(database: Any, table: str, ids: list[str]) -> list[dict] | None:
    """Page by a stable key so a long recording cannot crowd the next one out."""
    if getattr(database, "client", None) is None:
        return None
    columns = "take_id,moment_id,end_ms" if table == MOMENTS else "take_id,moment_id"
    rows: list[dict] = []
    try:
        for start in range(0, len(ids), 100):
            offset = 0
            while True:
                query = (_table(database, table).select(columns).in_("take_id", ids[start:start + 100])
                         .order("take_id").order("moment_id"))
                if table == MOMENTS:
                    query = query.order("rules_version")
                page = _rows(query.range(offset, offset + 499))
                rows.extend(page)
                if len(page) < 500:
                    break
                offset += len(page)
    except Exception as error:
        logger.warning("ai page counts unreadable: %s", error, exc_info=True)
        return None
    return rows


def _tallies(ids: list[str], moment_rows: list[dict] | None,
             reviews: list[dict] | None) -> dict[str, tuple[int, int, int]]:
    """{take id: (moments, labeled, latest end)}. Empty if either read failed."""
    if moment_rows is None or reviews is None:
        return {}
    labeled: dict[str, set[str]] = {}
    for row in reviews:
        labeled.setdefault(str(row.get("take_id") or ""), set()).add(str(row.get("moment_id") or ""))
    grouped: dict[str, list[str]] = {}
    ends: dict[str, int] = {}
    for row in moment_rows:
        take_id = str(row.get("take_id") or "")
        grouped.setdefault(take_id, []).append(str(row.get("moment_id") or ""))
        try:
            end = int(row.get("end_ms") or 0)
        except (TypeError, ValueError):
            end = 0
        ends[take_id] = max(ends.get(take_id, 0), end)
    out = {}
    for take_id in ids:
        moments = grouped.get(take_id, [])
        marked = labeled.get(take_id, set())
        out[take_id] = (
            len(moments),
            sum(1 for moment_id in moments if moment_id in marked),
            ends.get(take_id, 0),
        )
    return out


def _recording_rows(database: Any, takes: list[dict]) -> dict[str, dict]:
    """Lengths for the Takes that do not already carry one, in one read."""
    needed = []
    for take in takes:
        if _context_ms(take) is not None or not take.get("recording_id"):
            continue
        needed.append(str(take["recording_id"]))
    if not needed or getattr(database, "client", None) is None:
        return {}
    found: dict[str, dict] = {}
    try:
        ids = sorted(set(needed))
        for start in range(0, len(ids), 100):
            chunk = ids[start:start + 100]
            for row in _rows(_table(database, "recordings").select(
                    "id,duration,user_id").in_("id", chunk)):
                if isinstance(row, dict) and row.get("id"):
                    found[str(row["id"])] = row
    except Exception as error:
        logger.warning("ai page lengths unreadable: %s", error, exc_info=True)
    return found


def _context_ms(take: dict) -> int | None:
    raw_context = take.get("intake_context")
    context = raw_context if isinstance(raw_context, dict) else {}
    seconds = context.get("duration_sec")
    if seconds in (None, ""):
        return None
    try:
        return max(0, int(float(seconds) * 1000))
    except (TypeError, ValueError):
        return None


def _listed_length(take: dict, end_ms: int, recordings: dict[str, dict]) -> int:
    found = _context_ms(take)
    if found is not None:
        return found
    row = recordings.get(str(take.get("recording_id") or ""))
    user_id = str(take.get("user_id") or "")
    if isinstance(row, dict) and (not user_id or str(row.get("user_id") or "") == user_id):
        try:
            millis = int(float(row.get("duration") or 0) * 1000)
        except (TypeError, ValueError):
            millis = 0
        if millis:
            return millis
    return end_ms or 0


def _counted(database: Any, take: dict, source: str, title: str) -> dict:
    """One recording's counts. The list uses ``_with_counts`` for many at once."""
    moments = _moments(database, take)
    labels = _latest(database, str(take["id"]))
    return {
        "id": str(take["id"]),
        "title": title,
        "length_ms": _duration_ms(database, take, moments),
        "source": source,
        "labeled": sum(1 for moment in moments if moment["id"] in labels),
        "moments": len(moments),
        "created_at": str(take.get("created_at") or ""),
    }


def _take_title(take: dict) -> str:
    index = take.get("take_index")
    if isinstance(index, int) or (isinstance(index, str) and index.isdigit()):
        return f"Take {index}"
    return "Take"


def _visible(database: Any, recording_id: str) -> dict | None:
    getter = getattr(database, "v2_get_session_by_id", None)
    session = getter(str(recording_id)) if getter else None
    if not isinstance(session, dict) or not session.get("id"):
        return None
    if session.get("source") == "training_import":
        if (session.get("analysis_state") or "ready") != "ready":
            return None
        raw_context = session.get("intake_context")
        context = raw_context if isinstance(raw_context, dict) else {}
        if context.get("archived_at"):
            return None
        return session
    if session.get("source") != "audit_upload" or session.get("analysis_state") != "ready":
        return None
    eligible = _eligible(database, [session])
    if not eligible or not take_holds_training_yes(database, session["id"]):
        return None
    return eligible[0]


def remember_moments(database: Any, take: dict) -> None:
    """Keep this recording's moments. A miss never stops the Take.

    A recording that is still being written, and has no parts yet, is left
    alone. Opening a ready recording with no parts keeps one moment for it.
    """
    try:
        if not isinstance(take, dict) or not take.get("id"):
            return
        if _moments(database, take):
            return
        if not any(_snippet_window(clip) for clip in _snippets(database, take)):
            if take.get("analysis_state") != "ready":
                return
        _ensure_moments(database, take)
    except Exception:
        logger.warning("ai page moments were not kept take=%s",
                       take.get("id") if isinstance(take, dict) else None, exc_info=True)


def _moments(database: Any, take: dict) -> list[dict]:
    """Moments already kept for this recording. The list never computes them."""
    rows = _rows(_table(database, MOMENTS).select(
        "moment_id,start_ms,end_ms,rules_version,rank,first_review,cause_checkpoint,skipped_at").eq("take_id", str(take["id"])))
    found = []
    for row in rows:
        moment_id = str(row.get("moment_id") or "")
        if not moment_id:
            continue
        rank = row.get("rank")
        found.append({
            "id": moment_id,
            "start_ms": int(row["start_ms"]),
            "end_ms": int(row["end_ms"]),
            "rules": str(row.get("rules_version") or RULES),
            "rank": rank if isinstance(rank, int) else None,
            "cause_checkpoint": row.get("cause_checkpoint"),
            "skipped_at": row.get("skipped_at"),
            **({"first_review": row["first_review"]} if row.get("first_review") else {}),
        })
    found.sort(key=lambda moment: (
        moment["rank"] is None, moment["rank"] or 0, moment["start_ms"], moment["id"]))
    return found


def _ensure_moments(database: Any, take: dict) -> list[dict]:
    """The kept moments, or the first computation when none are kept yet."""
    moments = _moments(database, take) or _build_moments(database, take)
    if moments:
        _keep_causes(database, take, moments)
    return moments


def _build_moments(database: Any, take: dict, duration_ms: int | None = None) -> list[dict]:
    fresh = _pick(database, take, duration_ms)
    if not fresh:
        return []
    _keep_moments(database, take, fresh)
    return _moments(database, take) or fresh


def _keep_causes(database: Any, take: dict, moments: list[dict],
                 picked: set[str] | None = None) -> None:
    """The cause suggestion stays off this page. A miss does not block the label."""
    try:
        cause_picker_vv.keep_recording(database, take, moments, picked=picked)
    except Exception:
        logger.warning("ai page cause pick was not kept take=%s", take.get("id"), exc_info=True)


def _keep_moments(database: Any, take: dict, moments: list[dict]) -> None:
    """Insert once. A row already kept for this rules version stays as it is."""
    _table(database, MOMENTS).upsert([
        {
            "take_id": str(take["id"]),
            "recording_id": str(take["recording_id"]) if take.get("recording_id") else None,
            "moment_id": moment["id"],
            "start_ms": moment["start_ms"],
            "end_ms": moment["end_ms"],
            "rules_version": moment["rules"],
            "rank": moment.get("rank"),
        }
        for moment in moments
    ], on_conflict="take_id,moment_id,rules_version", ignore_duplicates=True).execute()


def _size(cues: dict) -> float:
    """How far one part sits from the speaker's usual. Unmeasured is zero."""
    values = [float(value) for value in (cues or {}).values()
              if isinstance(value, (int, float)) and not isinstance(value, bool)]
    if not values:
        return 0.0
    return math.sqrt(sum(value * value for value in values) / len(values))


def _shifts(database: Any, take: dict, snippets: list[dict]) -> dict[str, dict[str, float]]:
    """Each part's change from the speaker's usual, or from the library when
    there is no baseline. The pattern and the score stay out of this."""
    suites = _suites(snippets)
    if not suites:
        return {}
    user_id = str(take.get("user_id") or "")
    examples: list[dict] = []
    baseline = None
    if user_id:
        try:
            examples = list((acted_examples.listing(database, user_id) or {}).get("recordings") or [])
        except Exception as error:
            logger.warning("ai page library unreadable: %s", error, exc_info=True)
        try:
            baseline = vv_baseline.load(database, user_id)
        except Exception as error:
            logger.warning("ai page baseline unreadable: %s", error, exc_info=True)
    found = moment_picker_vv.deviations(suites, baseline)
    if found or vv_baseline.ready(baseline):
        return found
    return moment_picker_vv._from_library(suites, examples)


def _pick(database: Any, take: dict, duration_ms: int | None = None) -> list[dict]:
    """Every part of a ready recording, shakiest first. The score stays here."""
    snippets = _snippets(database, take)
    shifts = _shifts(database, take, snippets)
    found = []
    for clip in snippets:
        window = _snippet_window(clip)
        if not window:
            continue
        found.append({
            "id": str(clip["id"]),
            "start_ms": window[0],
            "end_ms": window[1],
            "shake": _size(shifts.get(str(clip["id"])) or {}),
        })
    if not found:
        end = duration_ms if duration_ms is not None else _duration_ms(database, take, [])
        found.append({
            "id": "recording", "start_ms": 0, "end_ms": end if end > 0 else 1, "shake": 0.0,
        })
    found.sort(key=lambda moment: (-moment["shake"], moment["start_ms"], moment["id"]))
    found = tremble_detector.order(found, snippets)
    return [{
        "id": moment["id"], "start_ms": moment["start_ms"], "end_ms": moment["end_ms"],
        "rules": RULES, "rank": index,
    } for index, moment in enumerate(found)]


def picker_report(database: Any, take: dict, extra: dict | None = None) -> tuple[list[dict], dict]:
    """The moment picker's report for one recording. ``extra`` adds clips,
    such as a practice try, read against the same baseline. Internal."""
    snippets = _snippets(database, take)
    suites = {**_suites(snippets), **(extra or {})}
    if not suites:
        return snippets, {}
    user_id = str(take.get("user_id") or "")
    examples: list[dict] = []
    baseline = None
    if user_id:
        try:
            examples = list((acted_examples.listing(database, user_id) or {}).get("recordings") or [])
        except Exception as error:
            logger.warning("ai page library unreadable: %s", error, exc_info=True)
        try:
            baseline = vv_baseline.load(database, user_id)
        except Exception as error:
            logger.warning("ai page baseline unreadable: %s", error, exc_info=True)
    return snippets, moment_picker_vv.for_recording(suites, examples, baseline)


def _snippets(database: Any, take: dict) -> list[dict]:
    reader = getattr(database, "get_snippets_by_session", None)
    if reader is None:
        return []
    try:
        rows = reader(str(take["id"]), strict=True)
    except TypeError:
        try:
            rows = reader(str(take["id"]))
        except Exception as error:
            logger.warning("ai page snippets unreadable: %s", error, exc_info=True)
            return []
    except Exception as error:
        logger.warning("ai page snippets unreadable: %s", error, exc_info=True)
        return []
    return [row for row in rows or [] if isinstance(row, dict) and row.get("id")]


def _public_moment(moment: dict, label: dict | None, excluded: Exclusions | None = None) -> dict:
    body: dict[str, Any] = {
        "id": moment["id"],
        "start_ms": moment["start_ms"],
        "end_ms": moment["end_ms"],
        "rules": moment["rules"],
        "trembling": None,
        "cause": None,
    }
    if label and label.get("trembling") == "skip":
        return {**body, "trembling": "skip"}
    checkpoint = moment.get("cause_checkpoint")
    if checkpoint and checkpoint["base"] == (str(label["id"]) if label else None):
        body["checkpoint"] = _checkpoint_state(moment, checkpoint["state"], excluded)
    if not label:
        if moment.get("first_review"):
            body["first_answer"] = moment["first_review"]["answer"]
        return body
    if label.get("fragment_review"):
        evidence = label["fragment_review"]
        body["review"] = {"complete": evidence["complete"], "choices": {
            entry["id"]: entry.get("fragment_id", entry["result"])
            for entry in evidence["ranges"] if entry["result"] != "unseen"
        }}
    if label.get("trembling") == "no":
        body["trembling"] = label["trembling"]
    elif label.get("trembling") == "yes":
        body["trembling"] = "yes"
        body["cause"] = label.get("cause")
        if label.get("fragments"):
            body["fragments"] = label["fragments"]
        elif label.get("fragment_start_ms") is not None:
            body["fragments"] = [{"id": moment["id"] + "~original", "cause": label["cause"],
                                  "start_ms": label["fragment_start_ms"], "end_ms": label["fragment_end_ms"]}]
    return body


def _label_history(database: Any, take_id: str) -> list[dict]:
    rows = _rows(_table(database, TABLE).select(
        "id,moment_id,trembling,cause,labeled_at,fragment_start_ms,fragment_end_ms,blind,fragment_review")
        .eq("take_id", take_id))
    # Legacy storage forces blind=true. A guided review is a separate
    # source of evidence and must stay out of the blind comparison.
    rows = [{**row, "blind": False} if row.get("fragment_review") is not None else row for row in rows]
    rows.sort(key=lambda row: (str(row.get("labeled_at") or ""), str(row.get("id") or "")))
    return rows


def _latest(database: Any, take_id: str) -> dict[str, dict]:
    """The database resolves corrections and exclusions together, including on long Takes."""
    found: dict[str, dict] = {}
    offset = 0
    while True:
        query = (_table(database, REVIEWS).select(
            "moment_id,trembling,cause,labeled_at,fragment_start_ms,fragment_end_ms,"
            "start_ms,end_ms,fragments,excluded_fragment_ids,id,fragment_review")
            .eq("take_id", take_id).order("moment_id"))
        page = _rows(query.range(offset, offset + 499))
        offset += len(page)
        found.update((str(row["moment_id"]), row) for row in page)
        if len(page) < 500:
            return found


def listen_only(review: dict | None) -> bool:
    return (review or {}).get("trembling") in ("no", "skip")


class Exclusions:
    """One Take only. Match identities and half-open original recording times."""

    def __init__(self, labels: dict, moments=()):
        skipped = {k: v for k, v in labels.items() if v.get("trembling") == "skip"}
        self.ids = set(skipped)
        self.ranges: list[tuple[int, int]] = []
        known = {m["id"]: m for m in moments}
        for key, row in skipped.items():
            self.ids.update(row.get("excluded_fragment_ids") or ())
            self.ids.update(p["id"] for p in row.get("fragments") or () if p.get("id"))
            window = row if row.get("start_ms") is not None else known.get(key, row)
            if window.get("start_ms") is not None and window.get("end_ms") is not None:
                self.ranges.append((window["start_ms"], window["end_ms"]))

        self.partial = {k for k, label in labels.items() if any(
            part.get("id") in self.ids for part in label.get("fragments") or () if isinstance(part, dict))}

    def whole(self, moment: dict) -> bool:
        return moment["id"] in self.partial or self.blocks(moment["id"], moment["start_ms"], moment["end_ms"])

    def blocks(self, key, start=None, end=None) -> bool:
        if key in self.ids:
            return True
        return start is not None and end is not None and any(
            start < b and a < end for a, b in self.ranges)


def training_parts(label: dict, excluded: Exclusions):
    """Emit the current Yes ranges only. No draft or skipped identity can be a target."""
    if label.get("trembling") != "yes" or label.get("fragment_review") is not None:
        return
    parts = label.get("fragments") or [{
        "start_ms": label.get("fragment_start_ms"), "end_ms": label.get("fragment_end_ms"),
        "cause": label.get("cause"),
    }]
    for part in parts:
        a, b = part.get("start_ms"), part.get("end_ms")
        if type(a) is int and type(b) is int and b > a and not excluded.blocks(part.get("id"), a, b):
            yield part


def blocked_clip(database: Any, take_id: str | None, snippet_id: str | None) -> bool:
    """Legacy practice must verify a whole clip before offering it or hearing a retry."""
    if getattr(database, "client", None) is None:
        return False
    if not take_id or not snippet_id:
        return True
    try:
        return str(snippet_id) in skipped_ids(database, str(take_id))
    except Exception:
        logger.warning("Cannot verify moment eligibility", exc_info=True)
        return True


def eligible_evidence(database: Any, evidence: tuple) -> tuple:
    """Do not feed a cached passage back into automatic chat coaching after Skip."""
    if getattr(database, "client", None) is None:
        return evidence
    takes = {s.take_id for item in evidence for s in item.sources if s.take_id and s.snippet_id}
    if not takes:
        return evidence
    try:
        skipped = skipped_pairs(database, takes)
    except Exception:
        logger.warning("Cannot verify passage eligibility", exc_info=True)
        return tuple(item for item in evidence if not any(s.snippet_id for s in item.sources))
    return tuple(item for item in evidence if not any(
        (s.take_id, s.snippet_id) in skipped for s in item.sources))


def skipped_ids(database: Any, take_id: str) -> set[str]:
    return {mid for _, mid in skipped_pairs(database, {str(take_id)})}


def skipped_pairs(database: Any, take_ids: set[str]) -> set[tuple[str, str]]:
    """Check current and previous supports together. A moment ID is local to its Take."""
    found: set[tuple[str, str]] = set()
    ids = sorted(take_ids)
    for start in range(0, len(ids), 50):
        offset = 0
        while True:
            query = (_table(database, "ai_page_excluded_moments").select("take_id,moment_id")
                     .in_("take_id", ids[start:start + 50])
                     .order("take_id").order("moment_id"))
            page = _rows(query.range(offset, offset + 499))
            found.update((str(row["take_id"]), str(row["moment_id"])) for row in page)
            if len(page) < 500:
                break
            offset += len(page)
    return found


def _moment(database: Any, session: dict, moment_id: Any) -> dict:
    found = {moment["id"]: moment for moment in _moments(database, session)}
    moment = found.get(str(moment_id or ""))
    if not moment:
        raise Refusal("INVALID_LABEL", None, 400)
    return moment


def _cause(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text in _CAUSE:
        return _CAUSE[text]
    if text in _CODES:
        return text
    return None


def _fragment(body: dict, moment: dict) -> tuple[int, int] | None:
    try:
        start, end = int(body["fragment_start_ms"]), int(body["fragment_end_ms"])
    except (KeyError, TypeError, ValueError):
        return None
    if start < moment["start_ms"] or end > moment["end_ms"] or end < start + 200:
        return None
    return start, end


def _insert(database: Any, session: dict, moment: dict, founder_id: str,
            trembling: str, fragment: tuple[int, int] | None, cause: str | None,
            fragments: list[dict] | None = None, review: dict | None = None) -> None:
    payload = {
        "take_id": str(session["id"]),
        "recording_id": str(session["recording_id"]) if session.get("recording_id") else None,
        "principal_id": session.get("principal") or session.get("owner_principal_id"),
        "moment_id": moment["id"],
        "start_ms": moment["start_ms"],
        "end_ms": moment["end_ms"],
        "trembling": trembling,
        "fragment_start_ms": None if fragment is None else fragment[0],
        "fragment_end_ms": None if fragment is None else fragment[1],
        "cause": cause,
        "labeled_by": str(founder_id),
        "blind": True,
        "rules_version": moment["rules"],
    }
    if fragments is not None:
        payload["fragments"] = fragments
    if review is not None:
        payload["fragment_review"] = review
    result = _table(database, TABLE).insert(payload).execute()
    if not getattr(result, "data", None):
        raise Refusal("NOT_KEPT", None, 409)


def _profile_language(database: Any, founder_id: str) -> str:
    reader = getattr(database, "get_user_proficient_languages", None)
    languages = reader(str(founder_id)) if reader else None
    if not isinstance(languages, list):
        return ""
    for item in languages:
        text = str(item or "").strip().lower()
        if text:
            return text
    return ""


def _duration_ms(database: Any, take: dict, moments: list[dict], *, recording: dict | None = None) -> int:
    found = _context_ms(take)
    if found is not None:
        return found
    if recording is None:
        recording = _recording(database, take)
    try:
        millis = int(float(recording.get("duration") or 0) * 1000)
    except (TypeError, ValueError):
        millis = 0
    if millis:
        return millis
    if moments:
        return max(moment["end_ms"] for moment in moments)
    return 0


def _recording(database: Any, take: dict) -> dict:
    reader = getattr(database, "get_recording", None)
    if reader is None or not take.get("recording_id"):
        return {}
    try:
        found = reader(str(take["recording_id"]), user_id=str(take.get("user_id") or "")) or {}
    except Exception as error:
        logger.warning("ai page recording unreadable: %s", error, exc_info=True)
        return {}
    return found if isinstance(found, dict) else {}


def _playback(database: Any, take: dict) -> tuple[str | None, int]:
    from services.audio_ref_resolver import resolve_playable_ref
    recording = _recording(database, take)
    ref = recording.get("audio_url") or recording.get("storage_path")
    url = None
    if ref:
        try:
            resolved = resolve_playable_ref(ref, expires_in=300)
        except Exception as error:
            logger.warning("ai page playback unreadable: %s", error, exc_info=True)
            resolved = None
        if isinstance(resolved, str) and resolved.startswith(("https://", "http://")):
            url = resolved
    return url, _duration_ms(database, take, [], recording=recording)


def _blind(value: Any) -> None:
    """The page's payload never carries a machine reading."""
    if isinstance(value, dict):
        for key, item in value.items():
            if any(hidden in str(key).lower() for hidden in _HIDDEN):
                raise Refusal("BLIND", None, 500)
            _blind(item)
    elif isinstance(value, list):
        for item in value:
            _blind(item)

"""The AI page: real recordings, every moment of each ranked shakiest first,
and the founder's labels.

A Take is listed when the Waiting Room would accept it and its speaker holds
the training yes. An upload is listed once its analysis is ready. Every piece
of a recording is a moment, so a recording with speech is never empty (N793).
The moments are kept the first time the list or the recording reads them, and
every later read uses those; the order, shakiest first, is read each time from
the tremble check's cues against the recording's own spread.
The page never receives a score, a pattern, or a suggested cause. Skip writes
nothing. No ends the moment. Yes keeps the fragment and the cause. A changed
answer is a new row; the newest wins.
"""
from __future__ import annotations

import logging
import math
from statistics import median, pstdev
from typing import Any

from services import acted_examples, moment_picker_vv, vv_baseline
from services.chats import _rows, _table
from services.pair_consent import take_holds_training_yes
from services.real_take_reviews import _eligible, _snippet_window, _take_query
from services.refusal import Refusal
from services.take_error_match import _suites
from services.training_import_request import start_training_import

logger = logging.getLogger(__name__)

TABLE = "ai_page_labels"
MOMENTS = "ai_page_moments"
#: Every piece of a recording is a moment, ranked shakiest first (N793).
RANK_RULES = "tremble-rank-1"
#: The tremble check's cues, which way is shakier, and the usual size of one
#: step of each. Loudness is left out: louder or softer can be either.
_TREMBLE = {
    "jitter_local": (1.0, 0.005), "shimmer_local": (1.0, 0.02),
    "hnr_db": (-1.0, 3.0), "pitch_mean_st": (1.0, 2.0),
}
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
    rows = [*_ready_takes(database), *_ready_uploads(database)]
    rows.sort(key=lambda row: row["created_at"], reverse=True)
    payload = {"recordings": [{key: row[key] for key in _PUBLIC} for row in rows]}
    _blind(payload)
    return payload


def open_recording(database: Any, recording_id: str) -> dict:
    """One recording's trembling moments and a short playback address."""
    session = _visible(database, recording_id)
    if not session:
        raise Refusal("NOT_FOUND", None, 404)
    moments = _ensure_moments(database, session)
    labels = _latest(database, str(session["id"]))
    url, duration = _playback(database, session)
    if not duration:
        duration = _duration_ms(database, session, moments)
    payload = {
        "id": str(session["id"]),
        "playback": {"url": url, "duration_ms": duration},
        "moments": [_public_moment(moment, labels.get(moment["id"])) for moment in moments],
    }
    _blind(payload)
    return payload


def save_label(database: Any, founder_id: str, recording_id: str, body: Any) -> dict:
    """Insert one answer. Skip is not an answer. No keeps no cause."""
    session = _visible(database, recording_id)
    if not session or not isinstance(body, dict):
        raise Refusal("INVALID_LABEL", None, 400)
    moment = _moment(database, session, body.get("moment_id"))
    trembling = body.get("trembling")
    if trembling == "no":
        if body.get("cause") not in (None, "") or body.get("fragment_start_ms") is not None:
            raise Refusal("INVALID_LABEL", None, 400)
        _insert(database, session, moment, founder_id, "no", None, None)
        return {"saved": True}
    if trembling != "yes":
        raise Refusal("INVALID_LABEL", None, 400)
    cause = _cause(body.get("cause"))
    fragment = _fragment(body, moment)
    if not cause or not fragment:
        raise Refusal("INVALID_LABEL", None, 400)
    _insert(database, session, moment, founder_id, "yes", fragment, cause)
    return {"saved": True}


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


def begin_upload(database: Any, founder_id: str, audio_file: Any, form: Any) -> tuple[dict, int]:
    """One file through the existing training import. The language is the
    founder's own, already on the profile. The file name is the topic."""
    if audio_file is None or not getattr(audio_file, "filename", None):
        raise Refusal("AUDIO_REJECTED", None, 422)
    language = _profile_language(database, founder_id)
    if not language:
        raise Refusal("LANGUAGE_REQUIRED", None, 400)
    return start_training_import(
        database, audio_file, form, uploader_id=founder_id,
        topic=str(audio_file.filename), language=language,
    )


def _ready_takes(database: Any) -> list[dict]:
    raw = _rows(_take_query(database).order("created_at", desc=True).order("id").limit(200))
    chosen = []
    for take in _eligible(database, raw):
        if not take_holds_training_yes(database, take["id"]):
            continue
        chosen.append(_counted(database, take, "internal", _take_title(take)))
    return chosen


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
        chosen.append(_counted(database, {**session, "intake_context": context}, "external", title))
    return chosen


def _counted(database: Any, take: dict, source: str, title: str) -> dict:
    moments = _moments(database, take)
    if not any(moment["rules"] == RANK_RULES for moment in moments):
        moments = _keep_all(database, take, moments)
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


def _moments(database: Any, take: dict) -> list[dict]:
    """Moments already kept for this recording, one per piece (the newest rules win)."""
    rows = _rows(_table(database, MOMENTS).select(
        "moment_id,start_ms,end_ms,rules_version").eq("take_id", str(take["id"])))
    found: list[dict[str, Any]] = []
    for row in rows:
        moment_id = str(row.get("moment_id") or "")
        if not moment_id:
            continue
        found.append({
            "id": moment_id,
            "start_ms": int(row["start_ms"]),
            "end_ms": int(row["end_ms"]),
            "rules": str(row.get("rules_version") or moment_picker_vv.RULES_VERSION),
        })
    found.sort(key=lambda moment: (moment["rules"] != RANK_RULES, moment["start_ms"], moment["id"]))
    unique: dict[str, dict[str, Any]] = {}
    for moment in found:
        unique.setdefault(str(moment["id"]), moment)
    return sorted(unique.values(), key=lambda moment: (moment["start_ms"], moment["id"]))


def _keep_all(database: Any, take: dict, stored: list[dict]) -> list[dict]:
    """Every piece kept once as a moment. Kept rows and their labels stay."""
    try:
        fresh = _pick(database, take)
        if fresh:
            _keep_moments(database, take, fresh)
            return _moments(database, take) or fresh
    except Exception:
        logger.warning("ai page moments were not kept take=%s", take.get("id"), exc_info=True)
    return stored


def _ensure_moments(database: Any, take: dict) -> list[dict]:
    """Every piece of the recording, shakiest first. Kept the first time."""
    stored = _moments(database, take)
    if not any(moment["rules"] == RANK_RULES for moment in stored):
        stored = _keep_all(database, take, stored)
    if not stored:
        return []
    _keep_causes(database, take, stored)
    return ranked(_snippets(database, take), stored)


def ranked(snippets: list[dict], moments: list[dict]) -> list[dict]:
    """Shakiest first, steadiest last, unmeasured after them; time breaks ties.

    Each piece's tremble cues are read against this recording's own spread,
    so the order is within the file. The score never leaves the server."""
    cues = {str(snippet.get("id")): _tremble_cues(snippet) for snippet in snippets}
    spread: dict[str, float] = {}
    middle: dict[str, float] = {}
    for key, (_sign, scale) in _TREMBLE.items():
        values = [found[key] for found in cues.values() if key in found]
        if values:
            middle[key] = float(median(values))
            spread[key] = max(pstdev(values) if len(values) > 1 else 0.0, scale * 0.5)

    def shake(moment: dict) -> float | None:
        heard = cues.get(moment["id"]) or {}
        steps = [_TREMBLE[key][0] * (heard[key] - middle[key]) / spread[key]
                 for key in heard if key in spread]
        return sum(steps) / len(steps) if steps else None

    scored = [(shake(moment), moment) for moment in moments]
    scored.sort(key=lambda pair: (pair[0] is None, -(pair[0] or 0.0),
                                  pair[1]["start_ms"], pair[1]["id"]))
    return [moment for _score, moment in scored]


def _tremble_cues(snippet: dict) -> dict[str, float]:
    metrics = snippet.get("metrics")
    suite = metrics.get("vv") if isinstance(metrics, dict) else None
    vocal = suite.get("vocal") if isinstance(suite, dict) else None
    if not isinstance(vocal, dict):
        return {}
    return {key: float(vocal[key]) for key in _TREMBLE
            if isinstance(vocal.get(key), (int, float)) and not isinstance(vocal.get(key), bool)
            and math.isfinite(vocal[key])}


def _keep_causes(database: Any, take: dict, moments: list[dict]) -> None:
    """The cause suggestion stays off this page. A miss does not block the label."""
    try:
        from services.cause_picker_vv import keep_recording
        keep_recording(database, take, moments)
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
        }
        for moment in moments
    ], on_conflict="take_id,moment_id,rules_version", ignore_duplicates=True).execute()


def _pick(database: Any, take: dict) -> list[dict]:
    """Every piece of the recording that has a time window is a moment."""
    found = []
    for clip in _snippets(database, take):
        window = _snippet_window(clip)
        if not window:
            continue
        found.append({"id": str(clip["id"]), "start_ms": window[0], "end_ms": window[1],
                      "rules": RANK_RULES})
    found.sort(key=lambda moment: (moment["start_ms"], moment["id"]))
    return found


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


def _public_moment(moment: dict, label: dict | None) -> dict:
    body: dict[str, Any] = {
        "id": moment["id"],
        "start_ms": moment["start_ms"],
        "end_ms": moment["end_ms"],
        "rules": moment["rules"],
        "trembling": None,
        "cause": None,
    }
    if not label:
        return body
    if label.get("trembling") == "no":
        body["trembling"] = "no"
    elif label.get("trembling") == "yes":
        body["trembling"] = "yes"
        body["cause"] = label.get("cause")
    return body


def _latest(database: Any, take_id: str) -> dict[str, dict]:
    rows = _rows(_table(database, TABLE).select(
        "id,moment_id,trembling,cause,labeled_at").eq("take_id", take_id))
    rows.sort(key=lambda row: (str(row.get("labeled_at") or ""), str(row.get("id") or "")))
    return {str(row.get("moment_id")): row for row in rows}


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
            trembling: str, fragment: tuple[int, int] | None, cause: str | None) -> None:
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


def _duration_ms(database: Any, take: dict, moments: list[dict]) -> int:
    raw_context = take.get("intake_context")
    context = raw_context if isinstance(raw_context, dict) else {}
    seconds = context.get("duration_sec")
    if seconds not in (None, ""):
        try:
            return max(0, int(float(seconds) * 1000))
        except (TypeError, ValueError):
            pass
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
    return url, _duration_ms(database, take, [])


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

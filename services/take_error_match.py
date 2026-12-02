"""After a take is ready, name the moment that fits one of the user's errors.

The VV moment picker (N710) compares the take's moments with the user's
error and right-way pairs. The chat says which error, quotes the moment,
and shows the right way. A later try stores how far the attempt moved.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from math import hypot
from typing import Any

_CLOSER = (
    "To poszło bliżej właściwego sposobu.",
    "That moved closer to the right way.",
)
_FURTHER = (
    "To oddaliło się od właściwego sposobu.",
    "That moved further from the right way.",
)
_STAYED = (
    "To zostało mniej więcej tam, gdzie było.",
    "That stayed about where it was.",
)


def _copy(lines: tuple[str, str], language: str) -> str:
    """Steps 2, 3 and 5. The Polish sentence, or the English one."""
    return lines[language != "pl"]


def movement(attempt: Any, original: Any, right: Any, *, paired_error: Any = None) -> dict | None:
    """Fraction of the original distance to the intended cues removed by a retry.

    An overshoot can be farther from the reference. Each comparison uses
    the same cue in the original, intent and retry, in comparable units.
    """
    from services.moment_picker_vv import SCALES, flat

    heard, was, target = flat(attempt), flat(original), flat(right)
    reference = flat(paired_error) if paired_error is not None else was
    comparable = heard.keys() & was.keys() & target.keys()
    intended = sorted(key for key in reference.keys() & target.keys()
                      if abs(reference[key] - target[key]) >= SCALES[key] * 0.25)
    if len(comparable) < 3 or not intended or not all(key in comparable for key in intended):
        return None
    before = hypot(*((was[key] - target[key]) / SCALES[key] for key in intended))
    after = hypot(*((heard[key] - target[key]) / SCALES[key] for key in intended))
    moved = (before - after) / max(before, 0.25)
    if moved > 0.15:
        reading = "closer"
    elif moved < -0.15:
        reading = "further"
    else:
        reading = "same"
    return {"moved": round(moved, 3), "reading": reading}


def reading_line(moved: dict | None, language: str) -> str | None:
    """Step 5. Closer, further, or about the same. The number stays stored."""
    if not moved:
        return None
    if moved["reading"] == "closer":
        return _copy(_CLOSER, language)
    if moved["reading"] == "further":
        return _copy(_FURTHER, language)
    return _copy(_STAYED, language)


def _suites(snippets: list[dict]) -> dict[str, dict]:
    """Step 2. The moments of this take that already have a VV suite."""
    out = {}
    for snippet in snippets:
        metrics = snippet.get("metrics") if isinstance(snippet.get("metrics"), dict) else {}
        suite = metrics.get("vv") if isinstance(metrics, dict) else None
        if isinstance(suite, dict) and snippet.get("id"):
            out[str(snippet["id"])] = suite
    return out


def _quote(snippet: dict) -> str:
    """Step 2. The moment's words, shortened so the chat line stays short."""
    text = str(snippet.get("transcript") or "").strip()
    return text if len(text) <= 140 else text[:137].rstrip() + "…"


def _right_for(recordings: list[dict], pattern: str) -> dict | None:
    """Step 3. The right-way recording paired with this named error."""
    errors = {row["session_id"] for row in recordings
              if row.get("pattern") == pattern and row.get("role", "error") == "error"}
    for row in recordings:
        if row.get("role") == "correct" and row.get("pair_of") in errors:
            return row
    return None


def _approved_line(recordings: list[dict], pattern: str, right_words: str) -> str:
    """Step 3. An approved generated line for this error, when it differs from the pair."""
    for row in recordings:
        if row.get("role") != "correct" or row.get("pattern") != pattern:
            continue
        if not str(row.get("session_id") or "").startswith("clip:"):
            continue
        words = str(((row.get("clips") or [{}])[0]).get("words") or "").strip()
        if words and words != right_words:
            return words
    return ""


def choose(suites: dict[str, dict], recordings: list[dict],
           baseline: dict | None = None) -> dict | None:
    """Use the same qualifying evidence as the Waiting Room Picker."""
    from services.moment_picker_vv import for_recording

    suggestions = for_recording(suites, recordings, baseline)["suggestions"]
    if not suggestions:
        return None
    clip, hit = max(suggestions.items(), key=lambda item: item[1]["score"])
    return {"snippet_id": clip, "pattern": hit["pattern"], "score": hit["score"]}


def _line(snippet: dict, pattern: str, right_words: str, extra: str, language: str) -> str:
    """Steps 2 and 3. Which error, the quoted moment, and the right way."""
    quote = _quote(snippet)
    if language == "pl":
        text = f"Ten fragment — „{quote}” — wygląda na {pattern}. Właściwy sposób: {right_words}"
    else:
        text = f"This part — “{quote}” — looks like {pattern}. The right way: {right_words}"
    if extra:
        text += (" Albo ta wersja: " if language == "pl" else " Or this version: ") + extra
    return text


def announce(database: Any, user_id: Any, session_id: Any, arc_id: Any) -> bool:
    """Steps 2 and 3. Post the match into the chat once the take is ready."""
    if not user_id or not session_id or not arc_id:
        return False
    return _announce(database, str(user_id), str(session_id), str(arc_id))


def _pair_suites(right: dict, recordings: list[dict]) -> tuple[dict, dict] | None:
    """Steps 3 and 5. The error suite and the right-way suite stored with the ask."""
    error = next((row for row in recordings if row.get("session_id") == right.get("pair_of")), None)
    error_vv = ((error or {}).get("clips") or [{}])[0].get("vv") if error else None
    right_vv = ((right.get("clips") or [{}])[0]).get("vv")
    if isinstance(error_vv, dict) and isinstance(right_vv, dict):
        return error_vv, right_vv
    return None


def _announce(database: Any, user_id: str, session_id: str, arc_id: str) -> bool:
    """Steps 2 and 3. Build the chat row. False when no pair fits."""
    from services import acted_examples, intervention_review
    from services.chat_practice import META, sign_bot_metadata

    from services.vv_baseline import load as load_baseline, mark_appraisal

    snippets = database.get_snippets_by_session(session_id) or []
    suites = _suites(snippets)
    pairs = acted_examples.listing(database, user_id)["recordings"]
    pairs = pairs + intervention_review.evidence(database, user_id)
    chosen = choose(suites, pairs, load_baseline(database, user_id))
    if not chosen:
        return False
    snippet = next((row for row in snippets if str(row.get("id")) == chosen["snippet_id"]), None)
    right = _right_for(pairs, chosen["pattern"])
    if snippet is None or right is None:
        return False
    right_words = str(((right.get("clips") or [{}])[0]).get("words") or "").strip()
    suites_of = _pair_suites(right, pairs)
    if not right_words or suites_of is None:
        return False
    error_suite, right_suite = suites_of
    language = "pl"
    session = database.v2_get_session_by_id(session_id) or {}
    context = session.get("intake_context") or session.get("session_context") or {}
    if isinstance(context, dict) and str(context.get("language") or "").lower() == "en":
        language = "en"
    extra = _approved_line(pairs, chosen["pattern"], right_words)
    client_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"willab-take-error:{session_id}"))
    moment = {"arc_id": arc_id, "take_session_id": session_id,
              "snippet_id": chosen["snippet_id"], "practise": True}
    plan = {"tool": "right_way", "words": right_words, "pattern": chosen["pattern"],
            "error_vv": error_suite, "right_vv": right_suite}
    metadata = {"arc_id": arc_id, "take_session_id": session_id,
                "coach_moment": moment, META: plan}
    sign_bot_metadata(user_id, client_id, metadata)
    database.insert_lounge_messages(user_id, [{
        "client_id": client_id, "role": "bot", "kind": "text",
        "body": _line(snippet, chosen["pattern"], right_words, extra, language),
        "metadata": metadata,
        "client_created_at": datetime.now(timezone.utc).isoformat(),
    }])
    mark_appraisal(database, user_id)
    return True

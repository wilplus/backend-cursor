"""One official Take's private voice contribution, spot lists and steady offer (N780).

Nothing here is shown to a speaker (AC-9). A failure is logged and the Take
loop continues. A retry (a paired session), a training import, and a Take
whose session cannot be read never feed the voice reference. Chat answers
still feed it on their own path. Word
durations stay a rough stand-in until a forced aligner exists. Whisper also
drops some Polish fillers; the lists below can only count the fillers the
transcript kept.

The voice reference itself stays one row. Each contribution remembers whether
it came from a Take or from chat.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

STEADY_RULES = "n780-steady-1"
# AI-page external uploads, coach imports and acted examples (N708).
_IMPORT_SOURCE = "training_import"
_PL_VOWELS = set("aąeęioóuy")
_WORD = re.compile(r"[\wąćęłńóśźż'-]+", re.IGNORECASE)
_SENTENCE = re.compile(r"[.!?…][\"')\]]*$")
_COMMA = re.compile(r",[\"')\]]*$")


def automatic_steady() -> bool:
    """The founder's switch. Off until the environment says otherwise."""
    return (os.getenv("STEADY_REFERENCE_AUTOMATIC") or "").strip().lower() in {"1", "true", "yes", "on"}


def _offered(take_id: str) -> bool:
    """While automatic mode is on, one Take in ten is still shown to a reviewer."""
    if not automatic_steady():
        return True
    return hashlib.sha256(str(take_id).encode()).digest()[0] % 10 == 0


def agreement_holds(database: Any) -> bool:
    """False when the last 50 reviewed picks agree less than 8 in 10."""
    rows = recent_answers(database, 50)
    if len(rows) < 50:
        return True
    agreed = sum(1 for row in rows if row.get("agreed") is True)
    if agreed / 50 < 0.8:
        logger.warning(
            "steady reference: automatic mode ignored, agreement %s/50", agreed,
        )
        return False
    return True


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def clip_cues(suite: Any) -> dict[str, float]:
    """Vocal cues for one kept clip, including loudness level."""
    from services.moment_picker_vv import flat
    from services.vv_baseline import TREMBLE_CUES

    if not isinstance(suite, dict):
        return {}
    vocal = suite.get("vocal") if isinstance(suite.get("vocal"), dict) else suite
    cues = flat({"vocal": vocal})
    for key in TREMBLE_CUES:
        value = _finite(vocal.get(key) if isinstance(vocal, dict) else None)
        if value is not None:
            cues[key] = value
    return cues


def voice_contribution(clips: list[dict], words_by_clip: dict[str, list],
                       flagged: set[str]) -> dict | None:
    """One sample per kept clip, and the timed speech of those clips once."""
    from services.vv_baseline import _timed_speech

    samples = []
    words: list[dict] = []
    for clip in clips:
        identity = str(clip.get("id") or "")
        if not identity or identity in flagged:
            continue
        cues = clip_cues(clip.get("vv") if isinstance(clip.get("vv"), dict) else (clip.get("metrics") or {}).get("vv"))
        if not cues:
            continue
        samples.append({"snippet_id": identity, "cues": cues})
        words.extend(words_by_clip.get(identity) or [])
    if not samples:
        return None
    seconds = round(_timed_speech(words, 3600.0), 3)
    if seconds < 0.5:
        return None
    return {"source": "take", "seconds": min(seconds, 3600.0), "samples": samples}


def _boundary(word: str) -> str:
    text = word.strip()
    if _SENTENCE.search(text):
        return "sentence_end"
    if _COMMA.search(text):
        return "comma"
    return "mid_sentence"


def _token(text: str) -> str:
    found = _WORD.findall(text.lower())
    return found[0] if found else ""


def _with_transcript_marks(words: list[dict], transcript: str) -> list[dict]:
    """Whisper-1 often returns words with no comma or full stop. The transcript has them."""
    if any(_boundary(str(word.get("word") or "")) != "mid_sentence" for word in words):
        return words
    if not transcript:
        return words
    lowered = transcript.lower()
    cursor = 0
    marked = []
    for word in words:
        token = _token(str(word.get("word") or ""))
        if not token:
            marked.append(word)
            continue
        found = lowered.find(token, cursor)
        if found < 0:
            marked.append(word)
            continue
        tail = transcript[found + len(token): found + len(token) + 1]
        extra = tail if tail in ",.!?…" else ""
        marked.append({**word, "word": f"{word.get('word') or ''}{extra}"})
        cursor = found + len(token)
    return marked


def _gaps(words: list[dict], pauses: list[tuple[float, float]]) -> list[dict]:
    ordered = sorted(words, key=lambda word: word["start"])
    gaps = []
    for start, end in pauses:
        if end <= start:
            continue
        mid = (start + end) / 2
        before = None
        for index, word in enumerate(ordered):
            if word["start"] <= mid:
                before = index
        if before is None or before + 1 >= len(ordered):
            continue
        gaps.append({
            "seconds": round(end - start, 3), "time": round(start, 3),
            "kind": _boundary(str(ordered[before].get("word") or "")),
        })
    return gaps


def _stretches(words: list[dict], pauses: list[tuple[float, float]]) -> list[dict]:
    ordered = sorted(words, key=lambda word: word["start"])
    if not ordered:
        return []
    regions: list[tuple[float, float]] = []
    cursor = float(ordered[0]["start"])
    for start, end in sorted(pauses):
        if start > cursor:
            regions.append((cursor, start))
        cursor = max(cursor, end)
    if float(ordered[-1]["end"]) > cursor:
        regions.append((cursor, float(ordered[-1]["end"])))
    stretches = []
    for start, end in regions:
        if end <= start:
            continue
        count = sum(1 for word in ordered if start <= (word["start"] + word["end"]) / 2 < end)
        if count:
            stretches.append({"seconds": round(end - start, 3), "words": count, "time": round(start, 3)})
    return stretches


def _polish_syllables(word: str) -> int:
    letters = re.sub(r"[^a-ząćęłńóśźż]", "", word.lower())
    count = 0
    for index, letter in enumerate(letters):
        if letter == "i" and index + 1 < len(letters) and letters[index + 1] in _PL_VOWELS:
            continue
        if letter in _PL_VOWELS:
            count += 1
    return count


def _english_syllables(word: str) -> int:
    return len(re.findall(r"[aeiouy]+", word.lower()))


def _syllable_times(words: list[dict], language: str) -> list[dict]:
    rough = language != "pl"
    rows = []
    for word in words:
        duration = _finite(word.get("end")) 
        start = _finite(word.get("start"))
        if duration is None or start is None or duration <= start:
            continue
        count = _polish_syllables(str(word.get("word") or "")) if not rough else _english_syllables(str(word.get("word") or ""))
        if count < 1:
            continue
        rows.append({
            "seconds": (duration - start) / count, "time": start, "rough": rough,
        })
    return rows


def _filler_phrases(language: str) -> list[list[str]]:
    from services.vv_suite import _LISTS

    lists = _LISTS["pl"] if language == "pl" else _LISTS["en"]
    phrases = []
    for phrase in lists["fillers"]:
        parts = [_token(part) for part in phrase.split()]
        parts = [part for part in parts if part]
        if parts:
            phrases.append(parts)
    phrases.sort(key=len, reverse=True)
    return phrases


def _fillers(words: list[dict], language: str) -> list[dict]:
    phrases = _filler_phrases(language)
    singles = {parts[0] for parts in phrases if len(parts) == 1}
    tokens = [_token(str(word.get("word") or "")) for word in words]
    hits = []
    index = 0
    while index < len(words):
        matched = 0
        for parts in phrases:
            width = len(parts)
            if tokens[index:index + width] == parts:
                matched = width
                break
        if not matched:
            index += 1
            continue
        nxt = index + matched
        following = tokens[nxt] if nxt < len(tokens) else ""
        hits.append({
            "time": round(float(words[index]["start"]), 3),
            "text": " ".join(tokens[index:nxt]),
            "before_word": bool(following) and following not in singles,
        })
        index = nxt
    return hits


def _timed_words(words: Any) -> list[dict]:
    rows = []
    for word in words or []:
        if not isinstance(word, dict):
            continue
        start, end = _finite(word.get("start")), _finite(word.get("end"))
        if start is None or end is None or end <= start:
            continue
        rows.append({"word": str(word.get("word") or ""), "start": start, "end": end})
    return rows


def build_spot_record(words: Any, pauses: list[tuple[float, float]], transcript: str,
                      language: str, *, take_id: str, user_id: str, created_at: str,
                      flagged: list[dict] | None = None, official: bool = True) -> dict:
    """The Take's lists. Items keep their time so a flagged moment can be left out later."""
    from services.vv_baseline import SPOT_VERSION

    timed = _with_transcript_marks(_timed_words(words), transcript)
    return {
        "take_id": str(take_id), "user_id": str(user_id), "spot_version": SPOT_VERSION,
        "official": official, "flagged": flagged or [], "created_at": created_at,
        "gaps": _gaps(timed, pauses), "stretches": _stretches(timed, pauses),
        "syllable_times": _syllable_times(timed, language), "fillers": _fillers(timed, language),
        "word_times": [word["start"] for word in timed],
        "duration_rough": True, "syllables_rough": language != "pl",
    }


def _pauses(signal: Any) -> list[tuple[float, float]]:
    from services.audio_metrics import pause_intervals_ms

    if signal is None:
        return []
    return [(start / 1000, end / 1000) for start, end in pause_intervals_ms(signal)]


def _clips(state: Any) -> list[dict]:
    clips = []
    for snippet in getattr(state, "persisted_snippets", ()) or ():
        if isinstance(snippet, dict) and snippet.get("id"):
            clips.append(snippet)
    return clips


def _words_for(words: list, clip: dict) -> list:
    from services.slide_word_split import slice_words_for_window

    start = int(clip.get("start_offset_ms") or 0)
    duration = int(clip.get("duration_ms") or 0)
    return slice_words_for_window(words, start, start + duration) if duration > 0 else []


def _library(database: Any, user_id: str) -> list:
    from services import acted_examples, intervention_review

    try:
        rows = acted_examples.listing(database, str(user_id)).get("recordings") or []
        return list(rows) + list(intervention_review.evidence(database, str(user_id)) or [])
    except Exception:
        logger.warning("speaker normal: library was not read user=%s", user_id, exc_info=True)
        return []


def _flagged_and_offer(database: Any, user_id: str, clips: list[dict], baseline: dict | None):
    from services.moment_picker_vv import clip_scores, deviations, signatures, steady_offers
    from services.take_error_match import _suites

    recordings = _library(database, user_id)
    suites = _suites(clips)
    suggestions: dict[str, Any] = {}
    scores: dict[str, float] = {}
    if suites:
        from services.moment_picker_vv import for_recording
        suggestions = for_recording(suites, recordings, baseline).get("suggestions") or {}
        scores = clip_scores(deviations(suites, baseline), signatures(recordings))
    offer_clips = []
    for clip in clips:
        start = int(clip.get("start_offset_ms") or 0)
        end = start + int(clip.get("duration_ms") or 0)
        suite = (clip.get("metrics") or {}).get("vv") if isinstance(clip.get("metrics"), dict) else None
        offer_clips.append({"id": clip["id"], "start_ms": start, "end_ms": end, "cues": clip_cues(suite)})
    return {str(key) for key in suggestions}, steady_offers(scores, suggestions, offer_clips)


def _created(database: Any, state: Any) -> str:
    found = take_created_at(database, str(state.session_id))
    return found or datetime.now(timezone.utc).isoformat()


def _session(database: Any, take_id: Any) -> dict | None:
    if database is None or not take_id:
        return None
    getter = getattr(database, "v2_get_session_by_id", None)
    if getter is None:
        return None
    try:
        session = getter(str(take_id))
    except Exception:
        logger.warning("speaker normal: take was not read take=%s", take_id, exc_info=True)
        return None
    return session if isinstance(session, dict) else None


def _official(state: Any, database: Any) -> bool:
    """This speaker's own spoken Take.

    A retry, a training import, and a session that cannot be read are not.
    An import whose row is missing must not feed the normal.
    """
    if getattr(state, "recording_kind", None) != "spoken" or getattr(state, "paired_session_id", None):
        return False
    if not (getattr(state, "user_id", None) and getattr(state, "words_all", None)):
        return False
    session = _session(database, getattr(state, "session_id", None))
    if session is None:
        return False
    return session.get("source") != _IMPORT_SOURCE


def capture(state: Any, *, database: Any) -> None:
    """After analysis, keep this Take's normal. Never raises."""
    try:
        if _official(state, database):
            _capture(state, database)
    except Exception:
        logger.warning("speaker normal failed sid=%s", getattr(state, "session_id", ""), exc_info=True)


def _capture(state: Any, database: Any) -> None:
    from services.vv_baseline import baseline_before

    words = list(state.words_all)
    clips = _clips(state)
    user_id, take_id = str(state.user_id), str(state.session_id)
    baseline = baseline_before(database, user_id, take_id)
    flagged, offer = _flagged_and_offer(database, user_id, clips, baseline)
    created = _created(database, state)
    language = state.transcription_language or "en"
    transcript = " ".join(str(clip.get("transcript") or "") for clip in clips)
    flagged_spans = []
    words_by = {}
    for clip in clips:
        identity = str(clip["id"])
        words_by[identity] = _words_for(words, clip)
        if identity in flagged:
            start = int(clip.get("start_offset_ms") or 0) / 1000
            end = start + int(clip.get("duration_ms") or 0) / 1000
            flagged_spans.append({"start": start, "end": end})
    save_spot_list(database, build_spot_record(
        words, _pauses(state.signal), transcript, language, take_id=take_id, user_id=user_id,
        created_at=created, flagged=flagged_spans, official=True,
    ))
    if offer:
        save_steady(database, {
            "take_id": take_id, "user_id": user_id, "candidates": offer["candidates"],
            "shown_order": offer["shown_order"], "steadier": offer["steadier"],
            "rules_version": STEADY_RULES, "offered": _offered(take_id), "created_at": created,
        })
    contribution = voice_contribution(clips, words_by, flagged)
    if contribution:
        record_contribution(database, user_id, take_id, contribution)
    try:
        from services.cause_picker_vv import keep_capture
        keep_capture(database, state, words, clips, flagged, language)
    except Exception:
        logger.warning("cause pick was not kept sid=%s", take_id, exc_info=True)
    try:
        from services.intervention_picker_vv import keep_capture as keep_support
        keep_support(database, state, words, clips, flagged, language)
    except Exception:
        logger.warning("tremble support was not kept sid=%s", take_id, exc_info=True)


def record_contribution(database: Any, user_id: str, take_id: str, contribution: dict) -> bool:
    """Insert once. The database adds the samples; a second insert does not."""
    row = {"take_id": str(take_id), "user_id": str(user_id), "contribution": contribution}
    return _insert(database, "insert_take_voice_contribution", "take_voice_contributions", row, "take_id")


def save_spot_list(database: Any, row: dict) -> bool:
    return _insert(database, "insert_take_spot_list", "take_spot_lists", row, "take_id")


def save_steady(database: Any, row: dict) -> bool:
    return _insert(database, "insert_take_steady_pick", "take_steady_picks", row, "take_id")


def forget_take(database: Any, take_id: str) -> None:
    """Erasing the Take removes the speech it added and the lists it kept."""
    _delete(database, "delete_take_voice_contribution", "take_voice_contributions", take_id)
    _delete(database, "delete_take_spot_list", "take_spot_lists", take_id)
    _delete(database, "delete_take_steady_pick", "take_steady_picks", take_id)


def answer_steady(database: Any, take_id: str, answer: str, picked_by: str) -> bool:
    """Moment A, moment B, or neither. The first answer stays."""
    if answer not in {"a", "b", "neither"}:
        return False
    method = getattr(database, "answer_take_steady_pick", None)
    picked_at = datetime.now(timezone.utc).isoformat()
    if method is not None:
        return bool(method(str(take_id), answer, str(picked_by), picked_at))
    pick = steady_row(database, take_id)
    if not isinstance(pick, dict) or pick.get("answer"):
        return False
    agreed = answer == pick.get("steadier") if answer in {"a", "b"} else False
    updated = (database.client.table("take_steady_picks").update({
        "answer": answer, "agreed": agreed, "picked_by": str(picked_by), "picked_at": picked_at,
    }).eq("take_id", str(take_id)).is_("answer", "null").execute().data or [])
    return bool(updated)


def contribution_row(database: Any, take_id: str) -> dict | None:
    return _one(database, "get_take_voice_contribution", "take_voice_contributions", take_id)


def steady_row(database: Any, take_id: str, *, excluded: set[str] | None = None) -> dict | None:
    """A stored reference predates review. Never reuse an excluded candidate."""
    pick = _one(database, "get_take_steady_pick", "take_steady_picks", take_id)
    if not pick:
        return None
    if excluded is None and _client(database) is not None:
        from services.ai_page import skipped_ids

        excluded = skipped_ids(database, take_id)
    if not excluded:
        return pick
    candidates = [c for c in pick.get("candidates") or [] if str(c.get("snippet_id")) not in excluded]
    return {**pick, "candidates": candidates}


def spot_rows(database: Any, user_id: str) -> list:
    method = getattr(database, "list_take_spot_lists", None) if database is not None else None
    if method is not None:
        return list(method(str(user_id)) or [])
    client = _client(database)
    if client is None:
        return []
    rows = (client.table("take_spot_lists").select("*")
            .eq("user_id", str(user_id)).execute().data or [])
    return rows


def recent_answers(database: Any, limit: int) -> list:
    method = getattr(database, "recent_steady_answers", None) if database is not None else None
    if method is not None:
        return list(method(limit) or [])
    client = _client(database)
    if client is None:
        return []
    return (client.table("take_steady_picks").select("agreed,picked_at")
            .not_.is_("answer", "null").order("picked_at", desc=True).limit(limit).execute().data or [])


def take_created_at(database: Any, take_id: str) -> str | None:
    if database is None:
        return None
    getter = getattr(database, "v2_get_session_by_id", None)
    if getter is None:
        return None
    try:
        session = getter(str(take_id)) or {}
    except Exception:
        logger.warning("speaker normal: take time was not read take=%s", take_id, exc_info=True)
        return None
    created = session.get("created_at") if isinstance(session, dict) else None
    return str(created) if created else None


def _client(database: Any):
    """The Supabase client, when this store has one. Test doubles often do not."""
    if database is None:
        return None
    client = getattr(database, "client", None)
    if client is None or not hasattr(client, "table"):
        return None
    return client


def _insert(database: Any, method_name: str, table: str, row: dict, key: str) -> bool:
    method = getattr(database, method_name, None) if database is not None else None
    if method is not None:
        return bool(method(row))
    client = _client(database)
    if client is None:
        return False
    created = (client.table(table).upsert(row, on_conflict=key, ignore_duplicates=True)
               .execute().data or [])
    return bool(created)


def _delete(database: Any, method_name: str, table: str, take_id: str) -> None:
    method = getattr(database, method_name, None) if database is not None else None
    if method is not None:
        method(str(take_id))
        return
    client = _client(database)
    if client is not None:
        client.table(table).delete().eq("take_id", str(take_id)).execute()


def _one(database: Any, method_name: str, table: str, take_id: str) -> dict | None:
    method = getattr(database, method_name, None) if database is not None else None
    if method is not None:
        row = method(str(take_id))
        return row if isinstance(row, dict) else None
    client = _client(database)
    if client is None:
        return None
    rows = (client.table(table).select("*").eq("take_id", str(take_id)).limit(1).execute().data or [])
    return rows[0] if rows else None

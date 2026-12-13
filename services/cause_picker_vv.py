"""The cause picker: why a flagged tremble happened (N781, N798).

Rules only. Every measure is read against this speaker's normal
(``vv_baseline.usual`` and ``percentile``). Fewer than five samples is
"can't tell" and pulls nothing. The same ``measure`` runs on a tremble,
on the Take's steady reference, and later on a retry. ``suggest`` is the
only place a cause is chosen. A steady reference keeps measures and no
cause.

Nothing here reaches a speaker (AC-9): not a cause, not a kind, not a
measure. The AI page stays blind. ``suggestion_shown`` stays false until
the founder designs the screen that may show a suggestion.

Hard word needs unusual timing and a second clue. A rare word stays
unknown: there is no word-frequency list yet. Text facts (a long word,
a number, a name, and straying from the previous Ideal Text) are not
checked again on a retry. Straying adds weight to searching when it is
known. It does not decide searching on its own, and a Take with no
previous plan is not blocked.

Known gap: ``snippet_transcription`` asks Whisper to keep fillers only
with an English prompt, so Polish fillers ("yyy", "eee") are dropped.
We count the fillers the transcript kept. The transcriber is not
changed here.
"""
from __future__ import annotations

import logging
import math
from typing import Any

from services.refusal import Refusal
from services.vv_baseline import MIN_SAMPLES

logger = logging.getLogger(__name__)

RULES_VERSION = "cause-picker-2"
PREVIOUS_VERSION = "cause-picker-1"
TABLE = "ai_page_cause_picks"
CAUSES = ("breath_and_pause", "searching", "hard_word")
BREATH_KINDS = ("none_before_phrase", "mid_phrase")
SEARCH_KINDS = ("first_take", "repeated", "long_silence_after_fluent_speech")
# Provisional until the founder sets them from blind labels (N781).
SHORT_GAP_RANK = 0.20
LONG_STRETCH_RANK = 0.80
ABOVE_USUAL_RANK = 0.50
SEARCH_WINDOW_S = 3.0
OPENING_SECONDS = 8.0
# In-order share of the spoken words still found in the previous Ideal Text.
# Below this, the speaker strayed. A fact about the text, not a retry check.
STRAY_KEPT = 0.60
# Added to searching's lead when the stray is known. It does not pass
# searching by itself. Provisional, same version as the other cutoffs.
STRAY_WEIGHT = 0.10
LONG_WORD_SYLLABLES = 4
SLOW_SYLLABLE_RANK = 0.90
# These decide a cause and are never rechecked on a retry.
TEXT_FACTS = ("strayed", "rare", "long", "number", "name")
_GAP_MEASURE = {
    "sentence_end": "sentence_gap", "comma": "comma_gap", "mid_sentence": "mid_sentence_gap",
}
# Keys that must not appear on anything a speaker is served (AC-9).
SPEAKER_KEYS = frozenset({
    "hard_word", "suggestion", "measures", "pulled", "cause",
    "also_heard", "suggestion_shown", "breath_and_pause", "none_before_phrase",
    "mid_phrase", "long_silence_after_fluent_speech", "cause_pick", "cause_picker",
})


def guard(payload: Any) -> None:
    """AC-9. Refuse a speaker payload that carries a cause, a kind, or a pulled measure."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in SPEAKER_KEYS or (key == "rules_version" and value in (RULES_VERSION, PREVIOUS_VERSION)):
                raise Refusal("CAUSE_PICK", None, 500)
            guard(value)
    elif isinstance(payload, list):
        for item in payload:
            guard(item)


def measure(window: Any, words: Any, pauses: Any = None, *,
            spot: Any = None, language: str = "en") -> dict:
    """The measures for one spot. No cause, and no comparison with a normal."""
    start, end = _span(window)
    timed = _words(words)
    gaps = _placed(timed, pauses, spot)
    gap, gap_end = _last_gap(gaps, start)
    since = gap_end if gap_end is not None else _speech_start(timed, start)
    stretch = _stretch(timed, since, start)
    heard = _between(timed, start - SEARCH_WINDOW_S, start)
    search_gaps = _gaps_between(gaps, start - SEARCH_WINDOW_S, start)
    return {
        "window": {"start": start, "end": end},
        "gap": _gap_view(gap, timed, start),
        "stretch": stretch,
        "speed_wpm": _speed(stretch),
        "breath_kind": _breath_kind(gap),
        "search": _search(heard, search_gaps, timed, language),
        "hard_word": _hard_word(timed, start, end, spot, language),
    }


def suggest(moment: Any, measures: dict, normal: Any, take_number: Any,
            previous_ideal_text: Any) -> dict:
    """The main cause, or none. Other passing causes are kept as also heard."""
    start, _end = _span(moment)
    spoken = _search_words(measures)
    strayed = strayed_from_plan(spoken, previous_ideal_text)
    breath = _breath_pulls(measures, normal)
    search = _search_pulls(measures, normal)
    if search and strayed is True:
        search = [*search, ("strayed", STRAY_WEIGHT)]
    if breath and _rushed(normal):
        breath = [*breath, ("speed", 0.0)]
    passed = []
    if breath:
        passed.append(("breath_and_pause", breath))
    if search:
        passed.append(("searching", search))
    hard = _hard_pulls(measures.get("hard_word") or {}, normal)
    if hard:
        passed.append(("hard_word", hard))
    passed.sort(key=lambda item: (-_score(item[1]), item[0]))
    winner = passed[0][0] if passed else None
    pulls = [name for name, _excess in passed[0][1]] if passed else []
    return {
        "suggestion": winner,
        "also_heard": [name for name, _pulls in passed[1:]],
        "kind": _kind(winner, measures, normal, take_number),
        "opening": "yes" if start < OPENING_SECONDS else "no",
        "pulled": pulls,
        "rules_version": RULES_VERSION,
        "suggestion_shown": False,
        "strayed": strayed,
    }


def strayed_from_plan(spoken: list[str], ideal: Any) -> bool | None:
    """True when the spoken words left the previous Ideal Text. None when there is no plan."""
    plan = str(ideal or "").strip()
    if not plan:
        return None
    from services.speaker_normal import _filler_phrases, _token

    fillers = {parts[0] for parts in _filler_phrases("en") if len(parts) == 1}
    fillers.update(parts[0] for parts in _filler_phrases("pl") if len(parts) == 1)
    said = [token for word in spoken if (token := _token(word)) and token not in fillers]
    target = [token for token in (_token(part) for part in plan.split()) if token and token not in fillers]
    if not said:
        return False
    cursor = matched = 0
    for word in said:
        while cursor < len(target) and target[cursor] != word:
            cursor += 1
        if cursor < len(target):
            matched += 1
            cursor += 1
    return matched / len(said) < STRAY_KEPT


def read_normal(database: Any, user_id: str, take_id: str, measures: dict, *,
                leave_out: Any = None) -> dict:
    """Each measured value's place in this speaker's samples. A missing rank pulls nothing."""
    from services.vv_baseline import percentile, usual

    found = {}
    for name, value in _wanted(measures).items():
        baseline = _baseline_name(name)
        summary = usual(database, user_id, baseline, take_id=str(take_id), leave_out=leave_out)
        rank = percentile(database, user_id, baseline, value, take_id=str(take_id), leave_out=leave_out)
        if not isinstance(summary, dict) or rank is None or int(summary.get("n") or 0) < MIN_SAMPLES:
            continue
        slot = {
            "rank": float(rank), "n": int(summary["n"]),
            "middle": summary.get("middle"), "spread": summary.get("spread"),
        }
        before = summary.get("before_word")
        if name == "filler_rate" and isinstance(before, dict):
            slot["before_word"] = before
        found[name] = slot
    return found


def _import_normal(spot: dict, measured: dict, leave: list[dict]) -> dict:
    """An uploaded speaker has only this recording. Never use the uploader's usual."""
    from services import vv_baseline as baseline

    spans = baseline._excluded(spot, spot["take_id"], leave)
    found = {}
    for name, value in _wanted(measured).items():
        key = _baseline_name(name)
        if key not in baseline.SPOT_SCALES:
            continue
        samples = baseline._numbers(baseline._spot_values(spot, key, spans))
        summary = baseline._summarise(samples, baseline.SPOT_SCALES[key])
        if summary:
            found[name] = {**summary, "rank": baseline._rank(samples, value)}
    return found


def keep(database: Any, take: dict, moments: list[dict], words: Any,
         pauses: Any = None, *, spot: Any = None, language: str = "en",
         previous_ideal_text: Any = None, take_number: Any = None) -> list[dict]:
    """Insert each tremble's suggestion, and the steady reference's measures, once."""
    number = take_number if take_number is not None else _take_number(take)
    plan = previous_ideal_text
    user_id, take_id = str(take.get("user_id") or ""), str(take.get("id") or "")
    imported = take.get("source") == "training_import"
    if imported:
        from services.speaker_normal import build_spot_record
        # All parts are reviewable, so exclude the part under review, not
        # every item in the queue. Never add this reference to a user profile.
        spot = build_spot_record(words, [], "", language, take_id=take_id, user_id="",
                                 created_at="", official=False)
        plan = ""
    elif plan is None:
        plan = plan_before(database, take)
    rows = []
    for moment in moments:
        window = _window(moment)
        if window is None:
            continue
        measured = measure(window, words, pauses, spot=spot, language=language)
        leave = [{"start": window["start"], "end": window["end"]}]
        if imported:
            normal = _import_normal(spot, measured, leave)
        else:
            normal = read_normal(database, user_id, take_id, measured, leave_out=leave) if user_id else {}
        decision = suggest(window, measured, normal, number, plan)
        rows.append(_stored(take, str(moment.get("id") or ""), "tremble", decision, measured))
    steady = _steady(database, take, words, pauses, spot=spot, language=language)
    if steady is not None:
        rows.append(steady)
    for row in rows:
        _insert(database, row)
    return rows


def keep_capture(database: Any, state: Any, words: list, clips: list, flagged: set[str],
                 language: str) -> None:
    """After an official Take's normal is kept. A failure is the caller's to log."""
    from services.speaker_normal import _pauses, _session

    take_id = str(state.session_id)
    session = _session(database, take_id) or {}
    moments = []
    for clip in clips:
        if str(clip.get("id")) not in flagged:
            continue
        start = int(clip.get("start_offset_ms") or 0)
        moments.append({"id": str(clip["id"]), "start_ms": start,
                        "end_ms": start + int(clip.get("duration_ms") or 0)})
    take = {
        "id": take_id, "user_id": str(state.user_id),
        "recording_id": session.get("recording_id"), "arc_id": session.get("arc_id"),
        "take_index": session.get("take_index"),
    }
    keep(database, take, moments, words, _pauses(getattr(state, "signal", None)),
         language=language or "en")


def keep_recording(database: Any, take: dict, moments: list[dict],
                   *, picked: set[str] | None = None) -> None:
    """When a recording is opened and its picks are not stored yet. Already-stored rows stay."""
    if not moments:
        return
    if picked is None:
        picked = stored_moment_ids(database, str(take.get("id") or ""))
    if all(str(moment.get("id") or "") in picked for moment in moments):
        return
    from services.real_take_reviews import _words
    from services import ai_page

    snippets = ai_page._snippets(database, take)
    words = [{"word": word["text"], "start": word["start_ms"] / 1000, "end": word["end_ms"] / 1000}
             for word in _words(snippets)]
    spot = None if take.get("source") == "training_import" else _spot_for(
        database, str(take.get("user_id") or ""), str(take["id"]))
    keep(database, take, moments, words, None, spot=spot, language=_language(take))


def for_training(database: Any, take_id: str) -> list[dict]:
    """The stored picks for one Take. Internal. Empty when the store cannot be read."""
    try:
        return [_decoded(row) for row in _rows(database, take_id)]
    except Exception:
        logger.warning("cause pick: training read failed take=%s", take_id, exc_info=True)
        return []


def predictions(database: Any, take_id: str) -> dict[str, str | None]:
    """Prefer the current rules, including an abstention, regardless of row order."""
    picks = for_training(database, take_id)
    return {str(row["moment_id"]): row.get("suggestion")
            for version in (PREVIOUS_VERSION, RULES_VERSION)
            for row in picks if row.get("spot") == "tremble" and row.get("rules_version") == version}


def prediction(database: Any, take_id: str, moment_id: str) -> str | None:
    return predictions(database, take_id).get(str(moment_id))


def reviewed_examples(database: Any, take_id: str, *, version: str = RULES_VERSION) -> list[dict]:
    """Private evaluation only. Recheck access and pair the original pick with the last blind answer."""
    from services import ai_page
    from services.real_take_reviews import _take_time

    session = ai_page._visible(database, take_id)
    if not session or session.get("source") != "audit_upload":
        return []
    current = ai_page._latest(database, take_id)
    excluded = ai_page.Exclusions(current)
    history: dict[str, list[dict]] = {}
    for label in ai_page._label_history(database, take_id):
        history.setdefault(str(label["moment_id"]), []).append(label)
    examples = []
    for pick in for_training(database, take_id):
        moment_id = str(pick.get("moment_id"))
        labels = history.get(moment_id)
        if not labels or pick.get("spot") != "tremble" or pick.get("rules_version") != version:
            continue
        if pick.get("suggestion_shown") is not False or any(row.get("blind") is not True for row in labels):
            continue
        # A re-open can compute a later version, after the answer was already known.
        predicted, first = _take_time(pick.get("computed_at")), _take_time(labels[0].get("labeled_at"))
        if not predicted or not first or predicted >= first:
            continue
        latest = current.get(moment_id) or {}
        if excluded.blocks(moment_id, latest.get("start_ms"), latest.get("end_ms")):
            continue
        for part in ai_page.training_parts(latest, excluded):
            if part.get("cause") in CAUSES:
                examples.append({
                    "take_id": take_id, "moment_id": moment_id, "rules_version": version,
                    "suggestion": pick.get("suggestion"), "cause": part["cause"],
                    "fragment_start_ms": part["start_ms"], "fragment_end_ms": part["end_ms"],
                    **({"fragment_id": part["id"]} if part.get("id") else {}),
                })
    return examples


def hard_word_validation(database: Any, take_ids: list[str]) -> dict[str, int]:
    """Confusion counts for eligible blind reviews. An abstention on a hard word is a miss."""
    totals = {"reviewed": 0, "hits": 0, "false_alarms": 0, "misses": 0, "abstained": 0}
    for take_id in dict.fromkeys(take_ids):
        for pair in reviewed_examples(database, take_id):
            totals["reviewed"] += 1
            totals["abstained"] += int(pair["suggestion"] is None)
            if pair["suggestion"] == "hard_word":
                totals["hits" if pair["cause"] == "hard_word" else "false_alarms"] += 1
            elif pair["cause"] == "hard_word":
                totals["misses"] += 1
    return totals


def plan_before(database: Any, take: dict) -> str:
    """The Ideal Text already on the project. Take 1 has no previous plan."""
    if _take_number(take) <= 1:
        return ""
    repo = getattr(database, "ideal_text", None)
    getter = getattr(repo, "get_coach_arc_ideal_text", None)
    arc = take.get("arc_id")
    if getter is None or not arc:
        return ""
    try:
        row = getter(str(arc)) or {}
    except Exception:
        logger.warning("cause pick: previous Ideal Text was not read", exc_info=True)
        return ""
    if not isinstance(row, dict):
        return ""
    return str(row.get("verified_text") or row.get("text") or "")


def _baseline_name(name: str) -> str:
    """The normal's measure. A hesitation is a mid-sentence gap of its own."""
    if name == "hesitation":
        return "mid_sentence_gap"
    return name


def _wanted(measures: dict) -> dict[str, float]:
    wanted: dict[str, float] = {}
    gap = measures.get("gap") or {}
    name = _GAP_MEASURE.get(str(gap.get("kind") or ""))
    if name and gap.get("seconds") is not None:
        wanted[name] = float(gap["seconds"])
    stretch = measures.get("stretch") or {}
    if stretch.get("seconds") is not None:
        wanted["stretch_seconds"] = float(stretch["seconds"])
    if stretch.get("words") is not None:
        wanted["stretch_words"] = float(stretch["words"])
    if measures.get("speed_wpm") is not None:
        wanted["speed"] = float(measures["speed_wpm"])
    search = measures.get("search") or {}
    if search.get("fillers_per_100") is not None:
        wanted["filler_rate"] = float(search["fillers_per_100"])
    hesitation = search.get("hesitation_s")
    if hesitation is not None:
        # The last gap can be a different mid-sentence pause from the one in
        # the 3 s window. Rank each against the same usual.
        same_pause = (
            name == "mid_sentence_gap"
            and abs(wanted.get("mid_sentence_gap", -1.0) - float(hesitation)) < 0.02
        )
        if not same_pause:
            wanted["hesitation"] = float(hesitation)
    if search.get("longest_pause_s") is not None:
        wanted["longest_gaps"] = float(search["longest_pause_s"])
    syllable = (measures.get("hard_word") or {}).get("syllable_seconds")
    if syllable is not None:
        wanted["syllable_time"] = float(syllable)
    return wanted


def _breath_pulls(measures: dict, normal: Any) -> list[tuple[str, float]]:
    gap = measures.get("gap") or {}
    name = _GAP_MEASURE.get(str(gap.get("kind") or ""))
    pulls = []
    rank = _rank(normal, name) if name else None
    if rank is not None and rank <= SHORT_GAP_RANK:
        pulls.append(("gap", SHORT_GAP_RANK - rank))
    for key, label in (("stretch_seconds", "stretch_seconds"), ("stretch_words", "stretch_words")):
        heard = _rank(normal, key)
        if heard is not None and heard >= LONG_STRETCH_RANK:
            pulls.append((label, heard - LONG_STRETCH_RANK))
    return pulls


def _search_pulls(measures: dict, normal: Any) -> list[tuple[str, float]]:
    pulls = []
    fillers = _rank(normal, "filler_rate")
    if fillers is not None and fillers > ABOVE_USUAL_RANK:
        pulls.append(("fillers", fillers - ABOVE_USUAL_RANK))
    pause = _rank(normal, "hesitation")
    if pause is None and (measures.get("search") or {}).get("hesitation_s") is not None:
        pause = _rank(normal, "mid_sentence_gap")
    if pause is not None and pause > ABOVE_USUAL_RANK:
        pulls.append(("hesitation", pause - ABOVE_USUAL_RANK))
    return pulls


def _hard_clues(hard: dict) -> list[str]:
    facts = hard.get("text") or {}
    clues = [key for key in ("long", "name", "number") if facts.get(key)]
    if hard.get("filler_directly_before"):
        clues.append("filler_directly_before")
    return clues


def _hard_pulls(hard: dict, normal: Any) -> list[tuple[str, float]]:
    rank = _rank(normal, "syllable_time")
    seconds = _finite(hard.get("syllable_seconds"))
    clues = _hard_clues(hard)
    if not clues or seconds is None or rank is None or rank < SLOW_SYLLABLE_RANK:
        return []
    slot = normal["syllable_time"]
    middle, spread = _finite(slot.get("middle")), _finite(slot.get("spread"))
    if middle is None or spread is None or seconds < middle + spread:
        return []
    return [("syllable_time", rank - SLOW_SYLLABLE_RANK), *((clue, 0.0) for clue in clues)]


def _rushed(normal: Any) -> bool:
    rank = _rank(normal, "speed")
    return rank is not None and rank > ABOVE_USUAL_RANK


def _kind(winner: str | None, measures: dict, normal: Any, take_number: Any) -> str | None:
    if winner == "breath_and_pause":
        return str(measures.get("breath_kind") or "none_before_phrase")
    if winner == "searching":
        if _long_silence(measures, normal):
            return "long_silence_after_fluent_speech"
        return "first_take" if _number(take_number) <= 1 else "repeated"
    return None


def _long_silence(measures: dict, normal: Any) -> bool:
    search = measures.get("search") or {}
    rank = _rank(normal, "longest_gaps")
    return bool(search.get("fluent_before")) and rank is not None and rank > 0


def _rank(normal: Any, name: str | None) -> float | None:
    if not name or not isinstance(normal, dict):
        return None
    slot = normal.get(name)
    if not isinstance(slot, dict):
        return None
    rank, count = slot.get("rank"), slot.get("n")
    if isinstance(rank, bool) or not isinstance(rank, (int, float)) or not math.isfinite(rank):
        return None
    if isinstance(count, bool) or not isinstance(count, int) or count < MIN_SAMPLES:
        return None
    return float(rank)


def _score(pulls: list[tuple[str, float]]) -> float:
    height = max((excess for name, excess in pulls if name not in ("speed", "strayed")), default=0.0)
    return height + sum(excess for name, excess in pulls if name == "strayed")


def _search_words(measures: dict) -> list[str]:
    return list((measures.get("search") or {}).get("words") or [])


def _placed(words: list[dict], pauses: Any, spot: Any) -> list[dict]:
    from services.speaker_normal import _gaps

    if pauses is not None:
        return _gaps(words, list(pauses))
    if isinstance(spot, dict):
        return [item for item in spot.get("gaps") or [] if isinstance(item, dict)]
    return []


def _last_gap(gaps: list[dict], tremble: float) -> tuple[dict | None, float | None]:
    chosen: tuple[dict, float] | None = None
    for gap in gaps:
        start, seconds = _finite(gap.get("time")), _finite(gap.get("seconds"))
        if start is None or seconds is None:
            continue
        end = start + seconds
        if end <= tremble + 0.05 and (chosen is None or end > chosen[1]):
            chosen = (gap, end)
    if chosen is None:
        return None, None
    return chosen


def _gap_view(gap: dict | None, words: list[dict], tremble: float) -> dict:
    if gap is None:
        return {"seconds": 0.0, "kind": _boundary_before(words, tremble), "time": None}
    return {
        "seconds": float(gap.get("seconds") or 0.0),
        "kind": str(gap.get("kind") or "mid_sentence"),
        "time": gap.get("time"),
    }


def _breath_kind(gap: dict | None) -> str:
    if isinstance(gap, dict) and gap.get("kind") == "mid_sentence":
        return "mid_phrase"
    return "none_before_phrase"


def _boundary_before(words: list[dict], tremble: float) -> str:
    from services.speaker_normal import _boundary

    earlier = [word for word in words if word["end"] <= tremble + 0.05]
    if not earlier:
        return "sentence_end"
    return _boundary(str(earlier[-1].get("word") or ""))


def _speech_start(words: list[dict], tremble: float) -> float:
    earlier = [word["start"] for word in words if word["start"] < tremble]
    return min(earlier) if earlier else 0.0


def _stretch(words: list[dict], since: float, until: float) -> dict:
    chosen = _between(words, since, until)
    return {"seconds": round(max(0.0, until - since), 3), "words": len(chosen)}


def _speed(stretch: dict) -> float | None:
    seconds, count = float(stretch.get("seconds") or 0), int(stretch.get("words") or 0)
    if seconds < 0.4 or count < 1:
        return None
    return round(count / seconds * 60, 1)


def _search(words: list[dict], gaps: list[dict], all_words: list[dict], language: str) -> dict:
    from services.vv_suite import verbal

    text = " ".join(str(word.get("word") or "") for word in words)
    said = verbal(text, "pl" if str(language).lower().startswith("pl") else "en")
    hesitations = [gap for gap in gaps if gap.get("kind") == "mid_sentence"]
    longest = max(gaps, key=lambda gap: float(gap.get("seconds") or 0), default=None)
    pause = max((float(gap.get("seconds") or 0) for gap in hesitations), default=None)
    return {
        "fillers_per_100": said.get("fillers_per_100"),
        "repetitions": said.get("repetitions"),
        "cut_words": said.get("cut_words"),
        "self_repairs": said.get("self_repairs"),
        "hesitation_s": None if pause is None else round(pause, 3),
        "longest_pause_s": None if longest is None else round(float(longest.get("seconds") or 0), 3),
        "fluent_before": _fluent_before(all_words, longest),
        "words": [str(word.get("word") or "") for word in words],
    }


def _fluent_before(words: list[dict], pause: dict | None) -> bool:
    if not isinstance(pause, dict) or pause.get("time") is None:
        return False
    from services.speaker_normal import _fillers

    end = float(pause["time"])
    earlier = [word for word in words if word["end"] <= end + 0.05]
    if not earlier:
        return False
    start = earlier[-1]["start"]
    window = [word for word in earlier if word["start"] >= start - SEARCH_WINDOW_S]
    return not _fillers(window, "en") and not _fillers(window, "pl")


def _hard_word(words: list[dict], start: float, end: float, spot: Any, language: str) -> dict:
    from services.speaker_normal import _filler_phrases, _token

    # A picker window often spans a sentence. Look beyond its midpoint.
    fillers = {parts[0] for parts in _filler_phrases(language) if len(parts) == 1}
    candidates = []
    for word in _between(words, start, end):
        if _token(word["word"]) in fillers:
            continue
        candidate = _word_evidence(words, word, spot, language)
        if candidate["syllable_seconds"] and _hard_clues(candidate):
            candidates.append(candidate)
    if candidates:
        return max(candidates, key=lambda candidate: candidate["syllable_seconds"])
    center = _word_under(words, start, end)
    if center is None or _token(center["word"]) in fillers:
        return {"word": None, "syllable_seconds": None, "filler_directly_before": False,
                "text": {"long": False, "number": False, "name": False, "rare": None}}
    return _word_evidence(words, center, spot, language)


def _word_evidence(words: list[dict], word: dict, spot: Any, language: str) -> dict:
    syllable = _syllable_time(word, spot, language)
    text = str(word.get("word") or "")
    return {
        "word": text.strip(),
        "start": word["start"], "end": word["end"],
        "syllable_seconds": syllable,
        "filler_directly_before": _filler_before(words, word, language),
        "text": {
            "long": _syllables(text, language) >= LONG_WORD_SYLLABLES,
            "number": any(character.isdigit() for character in text),
            "name": _name(words, word),
            "rare": None,
        },
    }


def _word_under(words: list[dict], start: float, end: float) -> dict | None:
    point = (start + end) / 2 if end > start else start
    covering = [word for word in words if word["start"] <= point <= word["end"]]
    if covering:
        return covering[0]
    overlapping = [word for word in words if word["start"] < end and word["end"] > start]
    if not overlapping:
        return None
    return min(overlapping, key=lambda word: abs(((word["start"] + word["end"]) / 2) - point))


def _syllable_time(word: dict, spot: Any, language: str) -> float | None:
    if isinstance(spot, dict):
        for item in spot.get("syllable_times") or []:
            if not isinstance(item, dict):
                continue
            when = _finite(item.get("time"))
            if when is not None and abs(when - word["start"]) <= 0.001 and _finite(item.get("seconds")) is not None:
                return round(float(item["seconds"]), 3)
    count = _syllables(str(word.get("word") or ""), language)
    duration = word["end"] - word["start"]
    if count < 1 or duration <= 0:
        return None
    return round(duration / count, 3)


def _syllables(text: str, language: str) -> int:
    from services.speaker_normal import _english_syllables, _polish_syllables

    if str(language).lower().startswith("pl"):
        return _polish_syllables(text)
    return _english_syllables(text)


def _filler_before(words: list[dict], word: dict, language: str) -> bool:
    from services.speaker_normal import _filler_phrases, _token

    index = next((i for i, item in enumerate(words) if item is word), -1)
    if index <= 0:
        return False
    previous = _token(str(words[index - 1].get("word") or ""))
    singles = {parts[0] for parts in _filler_phrases(language) if len(parts) == 1}
    return previous in singles


def _name(words: list[dict], word: dict) -> bool:
    text = str(word.get("word") or "").strip(" .,!?;:…\"'")
    if not text or not text[0].isupper():
        return False
    index = next((i for i, item in enumerate(words) if item is word), 0)
    if index == 0:
        return False
    previous = str(words[index - 1].get("word") or "")
    return previous[-1:] not in ".!?…"


def _gaps_between(gaps: list[dict], start: float, end: float) -> list[dict]:
    chosen = []
    for gap in gaps:
        when = _finite(gap.get("time"))
        if when is not None and start <= when < end:
            chosen.append(gap)
    return chosen


def _between(words: list[dict], start: float, end: float) -> list[dict]:
    return [word for word in words if start <= (word["start"] + word["end"]) / 2 < end]


def _words(words: Any) -> list[dict]:
    rows: list[dict[str, Any]] = []
    for word in words or []:
        if not isinstance(word, dict):
            continue
        start = _finite(word.get("start"))
        end = _finite(word.get("end"))
        if start is None and _finite(word.get("start_ms")) is not None:
            start = float(word["start_ms"]) / 1000
            end = float(word.get("end_ms") or 0) / 1000
        if start is None or end is None or end <= start:
            continue
        text = word.get("word") if word.get("word") is not None else word.get("text")
        rows.append({"word": str(text or ""), "start": start, "end": end})
    rows.sort(key=lambda word: float(word["start"]))
    return rows


def _span(window: Any) -> tuple[float, float]:
    if not isinstance(window, dict):
        return 0.0, 0.0
    start, end = _finite(window.get("start")), _finite(window.get("end"))
    if start is None and _finite(window.get("start_ms")) is not None:
        start = float(window["start_ms"]) / 1000
        end = float(window.get("end_ms") or window["start_ms"]) / 1000
    start = 0.0 if start is None else start
    end = start if end is None else end
    return start, end


def _window(moment: dict) -> dict | None:
    start, end = _span(moment)
    if end <= start and "start_ms" not in moment and "start" not in moment:
        return None
    return {"start": start, "end": max(end, start)}


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _number(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


def _take_number(take: dict) -> int:
    return _number(take.get("take_index") or take.get("take_number") or 1)


def _steady(database: Any, take: dict, words: Any, pauses: Any, *,
            spot: Any, language: str) -> dict | None:
    from services.speaker_normal import steady_row

    pick = steady_row(database, str(take.get("id") or ""))
    window = _steady_window(pick)
    if window is None:
        return None
    measured = measure(window, words, pauses, spot=spot, language=language)
    return _stored(take, str(window.get("id") or "steady"), "steady", {
        "suggestion": None, "also_heard": [], "kind": None, "opening": None,
        "pulled": [], "rules_version": RULES_VERSION, "suggestion_shown": False, "strayed": None,
    }, measured)


def _steady_window(pick: Any) -> dict | None:
    if not isinstance(pick, dict) or pick.get("answer") == "neither":
        return None
    answer = pick.get("answer")
    label = answer if answer in ("a", "b") else pick.get("steadier")
    for item in pick.get("candidates") or []:
        if isinstance(item, dict) and item.get("label") == label:
            start, end = item.get("start_ms"), item.get("end_ms")
            if _finite(start) is None or _finite(end) is None:
                return None
            return {"id": item.get("snippet_id") or label, "start_ms": start, "end_ms": end}
    return None


def _stored(take: dict, moment_id: str, spot: str, decision: dict, measures: dict) -> dict:
    recording = take.get("recording_id")
    return {
        "take_id": str(take.get("id") or ""),
        "recording_id": str(recording) if recording else None,
        "moment_id": moment_id,
        "spot": spot,
        "suggestion": decision.get("suggestion"),
        "also_heard": list(decision.get("also_heard") or []),
        "kind": decision.get("kind"),
        "opening": decision.get("opening"),
        "pulled": list(decision.get("pulled") or []),
        "measures": measures,
        "suggestion_shown": False,
        "rules_version": RULES_VERSION,
        "strayed": decision.get("strayed"),
    }


def _encoded(row: dict) -> dict:
    # N781's SQL suggestion column admits only the original two causes.
    # Keep the new rule's result with its evidence in the same immutable row.
    if row["suggestion"] != "hard_word":
        return row
    measures = row["measures"]
    hard = {**measures["hard_word"], "selected": True}
    return {**row, "suggestion": None, "measures": {**measures, "hard_word": hard}}


def _decoded(row: dict) -> dict:
    if (row.get("rules_version") == RULES_VERSION and row.get("spot") == "tremble"
            and row.get("suggestion") is None
            and ((row.get("measures") or {}).get("hard_word") or {}).get("selected") is True):
        return {**row, "suggestion": "hard_word"}
    return row


def _insert(database: Any, row: dict) -> bool:
    if not row.get("take_id") or not row.get("moment_id"):
        return False
    row = _encoded(row)
    method = getattr(database, "insert_ai_page_cause_pick", None)
    if method is not None:
        return bool(method(row))
    from services.speaker_normal import _client

    client = _client(database)
    if client is None:
        return False
    client.table(TABLE).upsert(
        row, on_conflict="take_id,moment_id,spot,rules_version", ignore_duplicates=True,
    ).execute()
    return True


def _rows(database: Any, take_id: str) -> list[dict]:
    method = getattr(database, "list_ai_page_cause_picks", None)
    if method is not None:
        return [row for row in method(str(take_id)) or [] if isinstance(row, dict)]
    from services.chats import _rows as read_rows
    from services.chats import _table

    return [row for row in read_rows(_table(database, TABLE).select("*").eq("take_id", str(take_id)))
            if isinstance(row, dict)]


def stored_moment_ids(database: Any, take_id: str) -> set[str]:
    """Only existence is needed here. Leave the measurements in the store."""
    try:
        if getattr(database, "list_ai_page_cause_picks", None) is not None:
            rows = _rows(database, take_id)
        else:
            from services.chats import _rows as read_rows, _table
            rows = read_rows(_table(database, TABLE).select("moment_id,spot,rules_version")
                             .eq("take_id", take_id).eq("spot", "tremble").eq("rules_version", RULES_VERSION))
        return {str(row.get("moment_id")) for row in rows
                if row.get("spot") == "tremble" and row.get("rules_version") == RULES_VERSION}
    except Exception:
        logger.warning("cause pick: stored rows were not read take=%s", take_id, exc_info=True)
        return set()


def _spot_for(database: Any, user_id: str, take_id: str) -> dict | None:
    if not user_id:
        return None
    from services.speaker_normal import spot_rows

    for row in spot_rows(database, user_id):
        if isinstance(row, dict) and str(row.get("take_id")) == take_id:
            return row
    return None


def _language(take: dict) -> str:
    context = take.get("intake_context")
    if not isinstance(context, dict):
        context = {}
    return str(take.get("language") or context.get("language") or "en")

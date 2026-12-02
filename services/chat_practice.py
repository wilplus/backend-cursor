"""Preserve a chat intervention and check the recorded retry against its exact cue."""
from __future__ import annotations

import hmac
import json
import math
import re
from typing import Any

from config import Config
from services.lounge_clips import chat_moment_reference
from services.speaking_coach_scope import normalize
from utils.ids import is_uuid

META = "chat_practice"
REPLY_ID = "chat_practice_reply_id"
COMPLETED = "chat_practice_completed"
RESOLUTION = "chat_practice_resolution"
SIGNATURE = "chat_practice_signature"
RECORDING_FOCUS = "speaking_recording_focus"
_SIGNED_FIELDS = (META, COMPLETED, "coach_moment", "place", "arc_id", "take_session_id", "chat")
_NEXT = re.compile(r"^(?:jak (?:to |go )?poprawic|jak to zrobic|how (?:can i |do i |to )?(?:fix|improve) (?:it|this|that))$")
_CORRECT = re.compile(
    r"\b(?:co (?:moge|mam|powinienem|powinnam) poprawic|co poprawic|"
    r"(?:slabsz|najslabsz)\w* (?:fragment|moment)\w*|"
    r"what (?:can|should) i improve|(?:weaker|weakest) (?:part|passage|moment)\w*|"
    r"(?:some|any|more) (?:criticism|critics|critique))\b"
)
_PROBLEMS = ("rushed", "slow")
_PACE_COPY = (
    "Możesz poprawić ten fragment utrzymując stałe tempo wypowiedzi! Spróbuj powtórzyć to jeszcze raz i utrzymać piłeczkę na środku paska.",
    "Try keeping a steady pace through this passage. Say it again and keep the ball in the middle of the bar.",
)
_PACE_DONE = (
    "Świetnie, tempo jest w porządku.",
    "Great, the pace is steady now.",
)
_SITS_WITH_RIGHT = (
    "To jest bliżej właściwego sposobu.",
    "That sits with the right way.",
)
_SITS_WITH_MOMENT = (
    "To nadal brzmi jak ten pierwotny moment.",
    "That still sounds like the original moment.",
)


def asks_how(question: str) -> bool:
    return bool(_NEXT.fullmatch(normalize(question)))


def asks_to_correct(question: str) -> bool:
    return asks_how(question) or bool(_CORRECT.search(normalize(question)))


def main_chat_continuation(database, user: str, turn: str, question: str, *, rows=None):
    from services.content_language import resolve_content_language

    language = resolve_content_language(typed_message=question)
    from services.speaking_coach_scope import continues_passage

    if rows is None:
        rows = speaking_rows(database, user)
    return repeat_offer(rows, user, language) if (
        asks_how(question) or continues_passage(question, rehearsal_only=True)
    ) else None


def speaking_rows(database, user: str, *, own_chat_id: str | None = None) -> list[dict]:
    reader = getattr(database, "get_lounge_messages_page", None)
    rows = reader(user, limit=40) if callable(reader) else []
    if own_chat_id:
        from services.own_chats import rows_in_chat

        rows = rows_in_chat(database, user, own_chat_id, rows or [])
    return [row for row in reversed(rows or []) if _main_scope(row.get("metadata") or {})]


def _same_personal_chat(database, user: str, first: dict, second: dict) -> bool:
    first_id = (first.get("metadata") or {}).get("chat_id")
    second_id = (second.get("metadata") or {}).get("chat_id")
    if first_id == second_id:
        return True
    if first_id and second_id:
        return False
    from services.own_chats import rows_in_chat

    active = first_id or second_id
    return bool(active and len(rows_in_chat(database, user, active, [first, second])) == 2)


def _main_scope(meta: dict) -> bool:
    return meta.get("place") == "speaking" and not meta.get("arc_id") and not meta.get("chat")


def _retry_scope_matches(row: dict, project: str | None, take: str, snippet: str) -> bool:
    meta = row.get("metadata") or {}
    if not project:
        return _main_scope(meta)
    return (meta.get("arc_id") == project and meta.get("take_session_id") == take
            and (meta.get("review_focus") or {}).get("snippet_id") == snippet)


def _copy(lines: tuple[str, str], language: str) -> str:
    return lines[language != "pl"]


def _offer(moment: dict, plan: dict, text: str) -> tuple[str, dict]:
    return text, {"coach_moment": {"playback": False, **moment}, META: plan}


def sniper(arc: str, take: str, clip: str, words: str, reading: str, language: str) -> tuple[str, dict]:
    return _offer(chat_moment_reference(arc, take, clip, practise=True, intervention="sniper"),
                  {"tool": "sniper", "words": words, "reading": reading}, _copy(_PACE_COPY, language))


def _matches(moment: dict, arc: str, take: str, snippet: str) -> bool:
    return (moment.get("arc_id"), moment.get("take_session_id"), moment.get("snippet_id")) == (arc, take, snippet)


def _signature(user: str, reply: str, meta: dict) -> str | None:
    secret = Config.SUPABASE_JWT_SECRET or Config.SUPABASE_SERVICE_ROLE_KEY
    if not secret:
        return None
    fields = {key: meta.get(key) for key in _SIGNED_FIELDS}
    for key in (RECORDING_FOCUS, RESOLUTION, "chat_practice_source"):  # Keep earlier signatures valid.
        if key in meta:
            fields[key] = meta[key]
    payload = json.dumps(["willab-chat-practice-v1", user, reply, fields],
                         sort_keys=True, separators=(",", ":"))
    return hmac.digest(secret.encode(), payload.encode(), "sha256").hex()


def sign_bot_metadata(user: str, reply: str, meta: dict) -> None:
    if any(key in meta for key in (META, COMPLETED, RECORDING_FOCUS, RESOLUTION)) and (signature := _signature(user, reply, meta)):
        meta[SIGNATURE] = signature


def _signed_bot_metadata(row: dict, user: str) -> dict:
    meta = row.get("metadata") or {}
    if row.get("role") != "bot" or row.get("chat_erased") or not isinstance(meta, dict):
        return {}
    reply, signature = row.get("client_id"), meta.get(SIGNATURE)
    if (not isinstance(reply, str) or not is_uuid(reply)
            or not isinstance(signature, str) or not re.fullmatch(r"[a-f0-9]{64}", signature)):
        return {}
    expected = _signature(user, reply, meta)
    return meta if expected and hmac.compare_digest(signature, expected) else {}


def recent_recording_focus(rows: Any, user: str) -> dict | None:
    latest: dict = next((row for row in reversed(rows or ()) if row.get("role") == "bot"
                   and row.get("kind") == "text" and not row.get("chat_erased")), {})
    metadata = _signed_bot_metadata(latest, user)
    focus = metadata.get(RECORDING_FOCUS) or metadata.get("coach_moment")
    coordinates = ("arc_id", "take_session_id", "snippet_id")
    if isinstance(focus, dict) and all(isinstance(focus.get(key), str) and focus[key] for key in coordinates):
        return {key: focus[key] for key in coordinates}
    return None


def authorized_retry(database, user: str, retry: str, arc: str, take: str, snippet: str) -> dict | None:
    """Read only a saved microphone attempt tied to this exact Sniper offer."""
    from services.lounge_voice_reply import read_attempt

    attempt = read_attempt(database, user, retry, (arc, None), by_message_id=True)
    if not attempt:
        return None
    source, heard = attempt
    parent = heard.get(REPLY_ID)
    if not is_uuid(parent):
        return None
    original = database.get_lounge_message_by_client_id(user, parent) or {}
    project = (original.get("metadata") or {}).get("arc_id")
    if not _retry_scope_matches(source, project, take, snippet):
        return None
    offer = offer_from_row(original, user)
    if offer and offer[1]["tool"] == "sniper" and _matches(offer[0], arc, take, snippet):
        from services.lounge_clips import owned_chat_moment

        owned = owned_chat_moment(database, user, take, snippet)
        if owned and str(owned[0].get("arc_id")) == arc:
            return heard
    return None


def opening_retry_id(database, user: str, reply: str, arc: str, take: str, snippet: str) -> str | None:
    row = database.get_lounge_message_by_client_id(user, reply) or {}
    offer = offer_from_row(row, user)
    if not offer or offer[1]["tool"] != "ai_audio" or not _matches(offer[0], arc, take, snippet):
        return None
    retry = offer[1].get("retry_message_id")
    if isinstance(retry, str) and is_uuid(retry) and authorized_retry(database, user, retry, arc, take, snippet):
        return retry
    return None


def opening_after_completion(database, user: str, row: dict, arc: str, take: str, snippet: str, language: str):
    """Offer the saved opening example only in response to an explicit audio request."""
    from services.ai_voice_clip import _practice_allowed, chat_opening_selection, principal_for
    from services.ai_voice_clone import available_to, voice_for

    meta = _signed_bot_metadata(row, user)
    if meta.get(COMPLETED) != _completion("pace", take, snippet):
        return None
    retry = (meta.get(RESOLUTION) or {}).get("retry_message_id")
    if not isinstance(retry, str) or not is_uuid(retry) or not available_to(user) or not voice_for(database, user):
        return None
    if _practice_allowed(database, principal_for(database, take, user)):
        return None
    heard = authorized_retry(database, user, retry, arc, take, snippet)
    if not heard or not chat_opening_selection(database, take, heard):
        return None
    moment = chat_moment_reference(arc, take, snippet, practise=True, intervention="ai_audio", playback=False)
    plan = {"tool": "ai_audio", "words": heard["transcript"], "retry_message_id": retry}
    return _offer(moment, plan, _copy(("Posłuchaj, jak może zabrzmieć początek.",
                                     "Listen to how the opening could sound."), language))


def published_pace(database, user: str, arc: str, take: str, language: str,
                   *, snippet: str | None = None, completed_rows: Any = ()) -> tuple[str, dict] | None:
    """Serve the Take's published Sniper only for the same recording and passage."""
    from services.ideal_text_feedback_bake import _bake_enabled
    from services.take_door import practice_allowed
    from services.tempo_stretch import pick_for_take

    read_core = getattr(database, "get_ideal_text_document_core", None)
    read_bake = getattr(database, "read_ideal_text_feedback_bake", None)
    if not (_bake_enabled() and callable(read_core) and callable(read_bake) and practice_allowed(database, take)):
        return None
    core = read_core(arc, user) or {}
    if str(core.get("source_take_session_id") or "") != take or not core.get("id"):
        return None
    bake = read_bake(arc, user, str(core["id"])) or {}
    if not any(
        (row.get("one_fix") or (row.get("presentation") or {}).get("one_fix")) == "tempo"
        for row in (bake.get("changes") or ()) if isinstance(row, dict)
    ):
        return None
    snippets = database.get_snippets_by_session(take) or []
    if not (chosen := pick_for_take(take, snippets)):
        return None
    clip = snippets[chosen["index"]]
    clip_id, words = str(clip.get("id") or ""), str(clip.get("transcript") or "").strip()
    if not clip_id or not words or (snippet and snippet != clip_id):
        return None
    if _completed_pace(completed_rows, user, take, clip_id):
        return None
    return sniper(arc, take, clip_id, words, chosen["reading"], language)


def offer_from_row(row: dict, user: str) -> tuple[dict, dict] | None:
    meta = _signed_bot_metadata(row, user)
    plan, moment = meta.get(META), meta.get("coach_moment")
    if (not isinstance(plan, dict) or not isinstance(moment, dict)
            or plan.get("tool") not in ("sniper", "ai_audio", "right_way")
            or not isinstance(plan.get("words"), str)):
        return None
    return moment, plan


def repeat_offer(rows: Any, user: str, language: str):
    latest = _open_offer(rows, user)
    current = offer_from_row(latest, user)
    if not current:
        return None
    moment, plan = current
    if plan["tool"] == "sniper":
        return _offer(moment, plan, _copy(_PACE_COPY, language))
    if plan["tool"] == "right_way":
        return _offer(moment, plan, _copy(
            ("Powiedz tę samą myśl w sposób, który właśnie ćwiczyliśmy.",
             "Try the same point with the delivery we just practised."), language,
        ))
    return _offer(moment, plan, _copy(
        ("Posłuchaj przykładu i powtórz fragment z mocniejszym początkiem.",
         "Listen to the example, then try the passage with a stronger opening."), language,
    ))


def _open_offer(rows, user: str) -> dict:
    for row in reversed(rows or ()):
        meta = _signed_bot_metadata(row, user)
        if META in meta:
            return row
        if COMPLETED in meta or isinstance(meta.get(RESOLUTION), dict) and meta[RESOLUTION].get("keep_offer") is False:
            break
    return {}


def move_on(question: str, rows, user: str, language: str):
    if normalize(question) not in {
        "move on", "let s move on", "next", "skip this", "idzmy dalej", "przejdzmy dalej", "pomin ten fragment",
    }:
        return None
    offer = _open_offer(rows, user)
    if reply := offer.get("client_id"):
        return _copy(("Dobrze, idźmy dalej. Co chcesz osiągnąć tym wystąpieniem?",
                      "Let’s move on. What do you want this talk to accomplish?"), language), {
            RESOLUTION: {"reply_id": reply, "outcome": "stopped", "keep_offer": False},
        }
    return None


def appraisal_reply(question: str, rows, user: str, language: str):
    """Keep the speaker's own answer distinct from any audio comparison."""
    latest: dict = next((row for row in reversed(rows) if row.get("role") == "bot" and row.get("kind") == "text"), {})
    pending = _signed_bot_metadata(latest, user).get(RESOLUTION)
    if not isinstance(pending, dict) or pending.get("outcome") != "awaiting_appraisal":
        return None
    text = normalize(question)
    if re.search(r"\b(?:harder|the same|still hard|not (?:any )?easier|not sure|trudniej|tak samo|nadal trudno|nie latwiej|nie wiem)\b", text):
        response = ("Dzięki, że mówisz, jak to czujesz. Możemy zostawić ten fragment albo wrócić do tego, co Ci pomoże.",
                    "Thanks for saying how it feels. We can leave this passage here or talk through what would help.")
    elif re.search(r"\b(?:easier|more manageable|better equipped|latwiej|latwiejsz\w*|bardziej wykonaln\w*)\b", text):
        response = ("To ważne, że ten moment wydaje Ci się łatwiejszy do opanowania. Możemy iść dalej.",
                    "You said that moment feels easier to handle now. We can move on.")
    else:
        return None
    return _copy(response, language), {
        RESOLUTION: {"reply_id": pending["reply_id"], "outcome": "reported_appraisal", "keep_offer": False},
        "chat_practice_appraisal": {"reply_id": pending["reply_id"], "speaker_report": question[:500]},
    }


def _completion(cue: str, take: str, clip: str) -> dict:
    return {"cue": cue, "take_session_id": take, "snippet_id": clip}


def _completed_pace(rows: Any, user: str, take: str, clip: str) -> bool:
    expected = _completion("pace", take, clip)
    return any(_signed_bot_metadata(row, user).get(COMPLETED) == expected for row in rows)


def clip_exercise(turn: str, words: str, *, appraisal: bool) -> dict:
    return {
        "chat_practice_source": turn,
        META: {"tool": "appraisal" if appraisal else "rewrite", "words": words},
    }


def _clip_retry(database, user: str, project: str | None, language: str,
                reply_id: str, source: dict, original_reply: dict, heard: dict):
    from services.lounge_voice_reply import read_attempt

    meta = _signed_bot_metadata(original_reply, user)
    original_id = meta.get("chat_practice_source")
    plan = meta.get(META)
    if not isinstance(original_id, str) or not is_uuid(original_id) or not isinstance(plan, dict) or plan.get("tool") not in ("rewrite", "appraisal"):
        return None
    before = read_attempt(database, user, original_id, (project,))
    if not before or not _same_personal_chat(database, user, source, before[0]):
        return None
    words = plan.get("words")
    said = heard.get("transcript")
    original_words = normalize(str(before[1].get("transcript") or ""))
    outcome = "unresolved"
    text = _UNHEARD_RETRY
    extra: dict = {}
    if isinstance(words, str) and isinstance(said, str) and _same_point(words, said, user, project or "", ""):
        if plan["tool"] == "appraisal":
            text = ("Na ile ten moment wydaje Ci się teraz do opanowania?",
                    "How manageable does that moment feel now?")
            outcome = "awaiting_appraisal"
        elif original_words and normalize(said) != original_words:
            text = ("Udało Ci się powiedzieć tę myśl w nowej wersji. Możemy iść dalej.",
                    "You got that point across in the revised wording. We can move on.")
            outcome = "improved"
            extra[COMPLETED] = {"cue": "wording", "source_turn": original_id}
    if outcome == "unresolved" and _had_unheard_try(database, user, reply_id):
        text = _ENOUGH_TRIES
        outcome = "stopped"
    return _copy(text, language), {
        **extra,
        "chat_voice_focus": {"turn_id": source["client_id"], "source": "clip", "playback": False},
        RESOLUTION: {"reply_id": reply_id, "outcome": outcome, "keep_offer": outcome == "unresolved"},
    }


_UNHEARD_RETRY = (
    "Nie udało mi się porównać tej próby. Możesz nagrać ten fragment jeszcze raz albo przejść dalej.",
    "I couldn’t compare that try. You can record the passage again or move on.",
)
_ENOUGH_TRIES = (
    "Zostawmy ten fragment na teraz. Możemy wrócić do celu wystąpienia.",
    "Let’s leave this passage here for now. We can go back to what you want the talk to do.",
)


def _had_unheard_try(database, user: str, reply: str) -> bool:
    read = getattr(database, "get_lounge_messages_page", None)
    if not callable(read):
        return False
    expected = {"reply_id": reply, "outcome": "unresolved", "keep_offer": True}
    return any(_signed_bot_metadata(row, user).get(RESOLUTION) == expected
               for row in read(user, limit=40) or ())


def recorded_retry(database, user: str, turn: str, project: str | None, question: str):
    """A linked attempt is evaluated before any earlier quote or general coaching."""
    from services.content_language import resolve_content_language

    read = getattr(database, "get_lounge_message_by_client_id", None)
    if not callable(read):
        return None
    meta = (read(user, turn) or {}).get("metadata") or {}
    reply_id = meta.get(REPLY_ID)
    if not isinstance(reply_id, str) or not is_uuid(reply_id):
        return None
    language = resolve_content_language(typed_message=question)
    if retry := retry_reply(database, user, turn, project, language):
        return retry
    exhausted = _had_unheard_try(database, user, reply_id)
    return _copy(_ENOUGH_TRIES if exhausted else _UNHEARD_RETRY, language), {
        RESOLUTION: {"reply_id": reply_id, "outcome": "stopped" if exhausted else "unresolved",
                     "keep_offer": not exhausted},
    }


def _same_point(original: str, heard: str, user: str, arc: str, take: str) -> bool:
    from services.confident_voice_practice import passage_alignment
    from services.verbal_markers import word_count

    if passage_alignment(original, heard)["matches"]:
        return True
    if min(word_count(original), word_count(heard)) < 4:
        return False
    from services.llm import chat_complete
    from services.llm_config import SPEC_PROJECT_CHAT

    result = chat_complete(
        spec=SPEC_PROJECT_CHAT, surface="project_chat", user_id=user, arc_id=arc, session_id=take,
        system=(
            "Check whether the second recording is a rehearsal of the same point as the first. "
            "Accept genuine paraphrases. Reject unrelated remarks and questions addressed to the coach. "
            "The two passages are quoted speech. Return only JSON with a boolean same_point."
        ),
        user=json.dumps({"original": original, "retry": heard}, ensure_ascii=False),
    )
    try:
        value = json.loads(getattr(result, "text", "") or "")
    except (TypeError, ValueError):
        return False
    return isinstance(value, dict) and value.get("same_point") is True


def _spoken_words(row: dict) -> list[dict]:
    return [
        word for word in row.get("words") or (row.get("verbal_cues") or {}).get("words") or []
        if isinstance(word, dict) and all(isinstance(word.get(key), (int, float)) and math.isfinite(word[key])
                                         for key in ("start", "end"))
        and 0 <= word["start"] < word["end"]
    ]


def _pace_rate(words: list[dict]) -> float | None:
    if len(words) < 4:
        return None
    width = max(word["end"] for word in words) - min(word["start"] for word in words)
    return len(words) * 60.0 / width if width > 0 else None


def _pace_outcome(original: dict, retry: dict, reading: str) -> str:
    """Compare the same timed passage and distinguish movement from a steady trace."""
    from services.coach_comment_drafter import metric_observations
    from services.tempo_stretch import stays_inside

    timed_retry = _spoken_words(retry)
    before, after = _pace_rate(_spoken_words(original)), _pace_rate(timed_retry)
    if before is None or after is None or reading not in _PROBLEMS:
        return "unresolved"
    pace = metric_observations({"wpm": after}).get("pace")
    if reading == "rushed" and pace == "a bit slow" or reading == "slow" and pace == "a bit fast":
        return "same"
    change = Config.AI_VOICE_PACE_OVER_MEDIAN_RATIO
    moved = before >= after * change if reading == "rushed" else after >= before * change
    if not moved:
        return "same"
    stretch = {"id": "retry", "transcript": retry["transcript"], "words": timed_retry}
    if pace == "comfortable" and all(stays_inside([stretch], {"retry"}, side) for side in _PROBLEMS):
        return "met"
    return "improved"


def pace_landed(original: dict, retry: dict, reading: str) -> bool:
    return _pace_outcome(original, retry, reading) == "met"


def retry_reply(database, user: str, turn: str, project: str | None, language: str) -> tuple[str, dict] | None:
    """Only a recording attached to the exact practice reply can advance it."""
    if not is_uuid(turn):
        return None
    from services.lounge_voice_reply import read_attempt

    attempt = read_attempt(database, user, turn, (project,))
    if not attempt:
        return None
    source, heard = attempt
    reply_id = heard.get(REPLY_ID)
    if not isinstance(reply_id, str) or not is_uuid(reply_id):
        return None
    row = database.get_lounge_message_by_client_id(user, reply_id) or {}
    if not _same_personal_chat(database, user, row, source):
        return None
    if (row.get("metadata") or {}).get("chat_practice_source"):
        return _clip_retry(database, user, project, language, reply_id, source, row, heard)
    if not (checked := offer_from_row(row, user)):
        return None
    moment, plan = checked
    meta = row.get("metadata") or {}
    arc, take, snippet = (str(moment.get(key) or "") for key in ("arc_id", "take_session_id", "snippet_id"))
    if (not all(is_uuid(key) for key in (arc, take, snippet))
            or (project and (project != arc or meta.get("arc_id") != project))
            or (not project and not _main_scope(meta))
            or not _retry_scope_matches(source, project, take, snippet)):
        return None
    from services.lounge_clips import owned_chat_moment
    from services.take_door import practice_allowed

    original = owned_chat_moment(database, user, take, snippet)
    if not original or str(original[0].get("arc_id")) != arc or not practice_allowed(database, take):
        return None
    return _take_retry_result(database, user, project, language, moment, plan, original[1], heard, source, reply_id)


def _take_retry_result(database, user: str, project: str | None, language: str, moment: dict,
                       plan: dict, original: dict, heard: dict, source: dict, reply_id: str):
    answer, metadata = _practice_result(database, user, project, language, moment, plan, original, heard)
    outcome = "improved" if COMPLETED in metadata else metadata.get("retry_outcome", "unresolved")
    attempts = plan.get("attempts", 0)
    if META in metadata and attempts >= 1:
        answer = _copy(_ENOUGH_TRIES, language)
        metadata = {}
    elif META in metadata:
        metadata[META] = {**metadata[META], "attempts": attempts + 1}
    resolution: dict[str, Any] = {"reply_id": reply_id, "outcome": outcome, "keep_offer": False}
    if COMPLETED in metadata and plan["tool"] == "sniper" and is_uuid(source.get("id")):
        resolution["retry_message_id"] = source["id"]
    if META not in metadata:
        metadata["coach_moment"] = chat_moment_reference(
            moment["arc_id"], moment["take_session_id"], moment["snippet_id"], playback=False,
        )
    return answer, {
        **metadata,
        RESOLUTION: resolution,
    }


def suite_place(attempt: dict, moment: dict, right: dict) -> str | None:
    """Which stored suite the attempt sits nearer, or None. No number leaves here."""
    from services.moment_picker_vv import flat

    heard, was, target = flat(attempt), flat(moment), flat(right)
    keys = heard.keys() & was.keys() & target.keys()
    if len(keys) < 3:
        return None
    def gap(other: dict) -> float:
        return sum((heard[key] - other[key]) ** 2 for key in keys)
    return "right" if gap(target) <= gap(was) else "moment"


def _suite_sentence(heard: dict, original: dict, language: str) -> str | None:
    metrics = original.get("metrics") if isinstance(original.get("metrics"), dict) else {}
    moment = metrics.get("vv") if isinstance(metrics, dict) else None
    review = metrics.get("intervention") if isinstance(metrics, dict) else None
    right = review.get("vv") if isinstance(review, dict) else None
    attempt = (heard.get("metrics") or {}).get("vv") if isinstance(heard, dict) else None
    place = None
    if isinstance(attempt, dict) and isinstance(moment, dict) and isinstance(right, dict):
        place = suite_place(attempt, moment, right)
    if place == "right":
        return _copy(_SITS_WITH_RIGHT, language)
    if place == "moment":
        return _copy(_SITS_WITH_MOMENT, language)
    return None


def _practice_result(database, user: str, project: str | None, language: str,
                     moment: dict, plan: dict, original: dict, heard: dict) -> tuple[str, dict]:
    retry = heard.get("metrics") or {}
    arc, take = moment["arc_id"], moment["take_session_id"]
    if not retry or not _same_point(plan["words"], heard.get("transcript") or "", user, arc, take):
        return _offer(moment, plan, _copy(_UNHEARD_RETRY, language))
    if plan.get("tool") == "right_way":
        return _right_way_try(plan, original, heard, language, moment)
    if plan["tool"] == "ai_audio":
        return _opening_retry(database, user, project, moment, plan, heard, language)
    outcome = _pace_outcome(original, heard, plan.get("reading", ""))
    if outcome == "improved":
        return _copy(("Tempo jest bliżej celu. Możemy iść dalej.",
                      "The pace is closer to what we wanted. We can move on."), language), {
            COMPLETED: _completion("pace", take, moment["snippet_id"]),
        }
    if outcome != "met":
        line = _UNHEARD_RETRY if outcome == "unresolved" else (
            "Jeśli chcesz spróbować jeszcze raz, trzymaj piłeczkę na środku. Możemy też iść dalej.",
            "If you want one more try, aim to keep the ball in the middle. We can also move on.",
        )
        answer, metadata = _offer(moment, plan, _copy(line, language))
        return answer, {**metadata, "retry_outcome": outcome}
    completed = {COMPLETED: _completion("pace", take, moment["snippet_id"])}
    return _copy(_PACE_DONE, language), completed


def _right_way_try(plan: dict, original: dict, heard: dict, language: str, moment: dict) -> tuple[str, dict]:
    """Steps 4 and 5. The attempt already has a VV suite. Say closer or further, and store the number."""
    from services.take_error_match import movement, reading_line

    attempt = (heard.get("metrics") or {}).get("vv")
    before = (original.get("metrics") or {}).get("vv")
    moved = movement(attempt, before, plan.get("right_vv"), paired_error=plan.get("error_vv"))
    if moved and moved["reading"] == "closer":
        return _copy(("Ten fragment jest bliżej tego, co ćwiczyliśmy. Możemy iść dalej.",
                      "That came closer to what we practised. We can move on."), language), {
            COMPLETED: _completion("delivery", moment["take_session_id"], moment["snippet_id"]),
            "vv_movement": moved,
        }
    line = reading_line(moved, language) or _copy((
        "Nagraj ten fragment jeszcze raz.",
        "Record that part once more.",
    ), language)
    text, meta = _offer(moment, plan, line)
    if moved:
        meta = {**meta, "vv_movement": moved}
    return text, meta


def _opening_retry(database, user: str, project: str | None, moment: dict, plan: dict, heard: dict, language: str):
    from services.lounge_voice_reply import read_attempt
    from services.ai_voice_clip import opening_emphasis_improved

    retry_id = plan.get("retry_message_id")
    previous = read_attempt(database, user, retry_id, (project,), by_message_id=True) if isinstance(retry_id, str) else None
    if previous and opening_emphasis_improved(previous[1], heard):
        return _copy(("Początek teraz wybrzmiewa mocniej.", "The opening now comes through more clearly."), language), {
            COMPLETED: _completion("opening", moment["take_session_id"], moment["snippet_id"]),
        }
    return _offer(moment, plan, _copy(
        ("Posłuchaj początku przykładu i daj pierwszym słowom więcej energii.",
         "Listen to the opening of the example and give the first words more energy."), language,
    ))

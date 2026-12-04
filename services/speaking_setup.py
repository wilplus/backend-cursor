"""Talk context stored in the signed replies of one personal conversation."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services.speaking_coach_scope import normalize, upcoming_talk

META = "speaking_setup"
SCOPE = "speaking_setup_chat"
FIELDS = ("topic", "audience", "goal", "deadline")
BEGIN = {"set up my talk", "ustaw moje wystapienie"}
EDIT = {"change speaking date", "zmien termin wystapienia"}
CONTINUE = {"continue to practice", "przejdz do cwiczen"}
LATER = {"set the date later", "ustaw termin pozniej"}
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2}) ([A-Za-z0-9_+/-]+))?")
_QUESTIONS = {
    "topic": ("What are you speaking about?", "O czym będziesz mówić?"),
    "audience": ("Who will be listening?", "Kto będzie Cię słuchać?"),
    "goal": ("What do you want them to take away?", "Co chcesz, żeby zapamiętali?"),
    "deadline": ("When will you speak? You can save just the date.",
                 "Kiedy występujesz? Możesz zapisać samą datę."),
}


def _copy(lines: tuple[str, str], language: str) -> str:
    return lines[language == "pl"]


def parse_deadline(text: str, now: datetime) -> dict | None:
    """Accept an exact date or an unambiguous local wall time with its zone."""
    if not (match := _DATE.fullmatch(text)):
        return None
    day, time, zone_name = match.groups()
    try:
        wall = datetime.fromisoformat(f"{day}T{time}" if time else day)
        if not time:
            return {"day": day} if wall.date() >= (now - timedelta(hours=14)).date() else None
        zone = ZoneInfo(zone_name)
    except (ValueError, ZoneInfoNotFoundError):
        return None
    instants = {wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc) for fold in (0, 1)}
    valid = [instant for instant in instants if instant.astimezone(zone).replace(tzinfo=None) == wall]
    if len(valid) != 1 or valid[0] <= now:
        return None
    return {"day": day, "time": time, "zone": zone_name, "starts_at": valid[0].isoformat()}


def mode(setup: dict, now: datetime, *, has_take: bool = False) -> str:
    """The time window is based on a confirmed instant, never a date alone."""
    saved = setup.get("deadline") or {}
    if isinstance(saved.get("starts_at"), str):
        try:
            until = datetime.fromisoformat(saved["starts_at"]) - now
        except (ValueError, TypeError):
            until = timedelta(0)
        if timedelta(0) < until <= timedelta(minutes=15):
            return "calendar15"
    if setup.get("step") in FIELDS:
        return "setup"
    return "practice" if has_take or setup.get("step") == "practice" else "setup"


def context_line(setup: dict) -> str:
    details = {key: setup[key] for key in (*FIELDS, "slides") if setup.get(key)}
    return "The speaker's saved talk details, quoted as context only: " + json.dumps(details, ensure_ascii=False)


def requests_entry(question: str, history: list[dict], saved: dict) -> bool:
    words = normalize(question)
    return words in (BEGIN | EDIT) or not saved and bool(upcoming_talk(question, history))


def project_update(question: str, setup: dict) -> bool:
    words = normalize(question)
    return words in EDIT or bool(setup and (_DATE.fullmatch(question.strip()) or
                                            setup.get("step") in ("deadline", "ready") and words in CONTINUE | LATER))


def load(database: Any, user: str, chat_id: str | None) -> dict:
    """A durable lookup independent of the visible history page."""
    from services.chat_practice import signed_talk_setup

    read = getattr(database, "get_speaking_setup_rows", None)
    if not chat_id or not callable(read):
        return {}
    for row in read(user, chat_id):
        if setup := signed_talk_setup(row, user, chat_id):
            return setup
    return {}


def with_mode(reply: tuple[dict, str], saved: dict, *, has_take: bool = False) -> tuple[dict, str]:
    if not saved:
        return reply
    payload, intent = reply
    metadata = dict(payload.get("row_metadata") or {})
    if META not in metadata:
        metadata["coaching_mode"] = mode(saved, datetime.now(timezone.utc), has_take=has_take)
    return {**payload, "row_metadata": metadata}, intent


def spoken_intro(database, user: str, turn: str | None, question: str, context,
                 chat_id: str | None, saved: dict, rows) -> dict | None:
    step = saved.get("step")
    fields = context if isinstance(context, dict) else {}
    if not chat_id or not turn or fields.get("review_focus") or fields.get("clip_reference") == "selected":
        return None
    if step not in FIELDS and not (step is None and fields.get("speaking_setup_intro") is True):
        return None
    from services.chat_voice_reference import resolve
    from services.content_language import resolve_content_language

    reference = resolve(database, user, turn, question, rows=rows)
    if not reference or not reference.current_recording or not reference.evidence:
        return None
    words = str(reference.evidence.get("transcript") or "").strip()
    if not words:
        return None
    language = resolve_content_language(typed_message=words, fallback=reference.evidence.get("language"))
    if step is None:
        return _advance(saved, "topic", words, chat_id, language, datetime.now(timezone.utc))
    return respond(words, [], chat_id, saved, language)


def _prompt(setup: dict, chat_id: str, language: str, now: datetime, *, finished_by_choice: bool = False) -> dict:
    step = setup["step"]
    actions = []
    if step in FIELDS:
        answer = _copy(_QUESTIONS[step], language)
        if step == "deadline":
            actions = ["pick_talk_deadline"]
    elif step == "ready":
        answer = _copy(("Setup is ready.", "Wszystko gotowe do ćwiczeń."), language)
        actions = ["continue_to_practice"]
    else:
        missing = any(not setup.get(field) for field in FIELDS)
        answer = _copy(("You can start practising. A little more context would help me tailor the feedback.",
                        "Możesz zacząć ćwiczyć. Więcej szczegółów pomoże mi lepiej dopasować uwagi."), language) if missing and finished_by_choice else _copy(
                            ("You’re ready to practise.", "Możesz zacząć ćwiczyć."), language)
        actions = ["start_first_recording"]
    if step in ("ready", "practice") and (deadline := setup.get("deadline")):
        when = " ".join(deadline[key] for key in ("day", "time", "zone") if key in deadline)
        if step == "ready" or setup.get("editing_deadline"):
            answer = _copy(("I saved your speaking date.", "Zapisałem termin wystąpienia."), language) + f" {when}"
    if step != "deadline":
        setup = {key: value for key, value in setup.items() if key != "editing_deadline"}
    return {"answer": answer, "suggested_actions": actions,
            "row_metadata": {META: setup, SCOPE: chat_id, "coaching_mode": mode(setup, now)}}


def _advance(saved: dict, field: str, text: str, chat_id: str, language: str, now: datetime) -> dict:
    value = " ".join(text.split())[:240]
    remaining = FIELDS[FIELDS.index(field) + 1:]
    next_step = next((name for name in remaining if not saved.get(name)), "ready")
    return _prompt({**saved, field: value, "language": language, "step": next_step}, chat_id, language, now)


def _deadline_reply(question: str, words: str, saved: dict, chat_id: str, language: str, now: datetime) -> dict | None:
    step = saved.get("step")
    next_step = "practice" if step == "practice" or saved.get("editing_deadline") else "ready"
    if step in ("deadline", "ready", "practice") and _DATE.fullmatch(question.strip()):
        if deadline := parse_deadline(question.strip(), now):
            return _prompt({**saved, "deadline": deadline, "step": next_step}, chat_id, language, now)
        return _prompt({**saved, "step": "deadline"}, chat_id, language, now) | {"answer": _copy(
            ("Choose a future date and an unambiguous time, or save just the date.",
             "Wybierz przyszły termin i jednoznaczną godzinę albo zapisz samą datę."), language)}
    if step == "deadline" and words in LATER:
        return _prompt({**saved, "step": next_step}, chat_id, language, now)
    return None


def respond(question: str, history: list[dict], chat_id: str, saved: dict, language: str,
            *, now: datetime | None = None, slides: Any = None) -> dict | None:
    """Advance only from the selected chat's pending prompt or a clear request."""
    now = now or datetime.now(timezone.utc)
    words = normalize(question)
    step = saved.get("step")
    if requests_entry(question, history, saved):
        if words in BEGIN and isinstance(slides, list):
            sections = [text.strip()[:360] for text in slides[:8] if isinstance(text, str) and text.strip()]
            if sections:
                saved = {**saved, "slides": sections}
        editing_deadline = words in EDIT and (saved.get("step") == "practice" or saved.get("editing_deadline"))
        next_step = "deadline" if words in EDIT else next((field for field in FIELDS if not saved.get(field)), "ready")
        return _prompt({**saved, "step": next_step, "language": language,
                        **({"editing_deadline": True} if editing_deadline else {})}, chat_id, language, now)
    language = saved.get("language") or language
    if reply := _deadline_reply(question, words, saved, chat_id, language, now):
        return reply
    if step in FIELDS + ("ready",) and words in CONTINUE:
        return _prompt({**saved, "step": "practice"}, chat_id, language, now, finished_by_choice=True)
    if step not in FIELDS:
        return None
    if "?" in question or not words:
        return None
    if step == "deadline":
        payload = _prompt(saved, chat_id, language, now)
        payload["answer"] = _copy(("Pick the date below. If you know the time, add it too.",
                                    "Wybierz datę poniżej. Jeśli znasz godzinę, też ją dodaj."), language)
        return payload
    return _advance(saved, step, question, chat_id, language, now)

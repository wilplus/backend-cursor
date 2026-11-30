"""First-Take voice setup and ordinary small talk."""
from __future__ import annotations

import logging
from typing import Any

from services.chat_context_note import build as context_note
from services.chat_mode import SMALL_TALK_PROMPT, is_skip
from services.vv_baseline import announce_ready, has_earlier_takes, load, public, ready, setup_can_record, setup_ready

logger = logging.getLogger(__name__)

OPENER = {
    "en": "Tell me about an ordinary part of your day.",
    "pl": "Opowiedz mi o zwykłej części swojego dnia.",
}
READY = {
    "en": "That's enough. You're ready to record.",
    "pl": "Wystarczy. Możesz nagrywać.",
}
FALLBACK = {
    "en": "What happened next?",
    "pl": "I co było dalej?",
}
LOCK_LINE = {
    "en": "Let’s establish your voice baseline.",
    "pl": "Ustalmy punkt odniesienia dla Twojego głosu.",
}
FELT_ENERGY = {
    "en": "How much energy did you feel while speaking?",
    "pl": "Ile energii czułeś podczas mówienia?",
}


def one_question(text: str) -> str:
    """Step 4. Keep a single question, and no more than twenty words."""
    line = (text or "").strip().split("\n")[0].strip()
    if "?" in line:
        line = line[:line.find("?") + 1]
    words = line.split()
    if len(words) > 20:
        line = " ".join(words[:20]).rstrip(".!,") + "?"
    if line and not line.endswith("?"):
        line += "?"
    return line


def _ask(question: str, history: list, note: str, language: str) -> str:
    """Step 4. One follow-up from the last answer. A fixed line if the model is down."""
    try:
        from services.llm import chat_complete
        from services.llm_config import SPEC_SPEAKING_COACH

        system = SMALL_TALK_PROMPT + "\n" + note + "\nReply in " + (
            "Polish." if language == "pl" else "English.")
        result = chat_complete(
            spec=SPEC_SPEAKING_COACH, system=system, user=(question or "").strip(),
            surface="warmup_chat",
        )
        asked = one_question(getattr(result, "text", "") or "")
        if asked:
            return asked
    except Exception:
        logger.warning("warmup chat: the follow-up was not written", exc_info=True)
    return FALLBACK.get(language, FALLBACK["en"])


def _result(text: str, note: str, record: dict) -> dict:
    return {
        "answer": text,
        "row_metadata": {"chat_mode": "small_talk", "vv_warmup": public(record), "context_note": note},
    }


def for_turn(database: Any, user_id: str, turn_id: str | None, question: str,
             history: list, language: str, *, topic: str | None) -> dict | None:
    """Confirm the saved turn while voice setup owns the report prompts."""
    from services.lounge_voice_reply import read_attempt

    getter = getattr(database, "get_user_vv_baseline", None)
    if getter is None:
        return None
    try:
        record = getter(user_id) or {}
    except Exception:
        logger.warning("warm-up: baseline status unavailable", exc_info=True)
        return None
    history = history or []
    if not ready(record) and has_earlier_takes(database, user_id):
        return None
    attempt = read_attempt(database, user_id, turn_id, (None,)) if turn_id else None
    evidence = attempt[1] if attempt and attempt[1].get("warmup") else None
    if setup_can_record(record) and not evidence:
        return None
    if evidence:
        language = evidence.get("language") or language
    note = context_note(topic, None, None, history)
    if setup_ready(record):
        announce_ready(database, user_id)
        text = READY.get(language, READY["en"])
    elif evidence:
        # Keep a durable reply for this turn. The screen reads the current
        # energy/feeling stage from the saved sample and supplies its choices.
        receipt = _result(FELT_ENERGY.get(language, FELT_ENERGY["en"]), note, record)
        receipt["row_metadata"]["vv_setup_receipt"] = True
        return receipt
    else:
        previous = next((row["content"] for row in reversed(history)
                         if row.get("role") == "assistant" and row["content"].endswith("?")), None)
        text = previous or OPENER.get(language, OPENER["en"])
    return _result(text, note, record)


def reply(database: Any, user_id: str, question: str, history: list,
          language: str, *, topic: str | None, session_has_recording: bool) -> dict | None:
    """Step 4. The small-talk reply, or None when this turn is not small talk."""
    from services.chat_mode import resolve
    from services.vv_baseline import listener_for

    record = load(database, user_id)
    if record is None:
        record = {"speech_seconds": 0.0, "cues": {}, "appraisal": False, "ready_announced": False, "listeners": {}}
    if record.get("setup_continued") and not has_earlier_takes(database, user_id):
        return None
    mode = resolve(
        has_baseline=ready(record),
        session_has_recording=session_has_recording,
        appraisal=bool(record.get("appraisal")),
        question=question,
        has_earlier_takes=has_earlier_takes(database, user_id),
    )
    if mode != "small_talk":
        return None
    heard = listener_for(record, "default") or {}
    note = context_note(topic, heard.get("listener"), heard.get("setting"), history or [])
    if ready(record) and not record.get("ready_announced"):
        announce_ready(database, user_id)
        text = READY.get(language, READY["en"])
    elif not (question or "").strip():
        text = OPENER.get(language, OPENER["en"])
    elif is_skip(question):
        text = FALLBACK.get(language, FALLBACK["en"])
    else:
        text = _ask(question, history, note, language)
    return _result(text, note, record)

"""The warm-up chat, mode small_talk (N718, step 4).

One short, open, curious question at a time, from a concrete noun or a
feeling in the last answer. Under twenty words. The speaker can skip.
At sixty seconds of neutral speech the baseline is saved and they are
told they are ready. No number is spoken.
"""
from __future__ import annotations

import logging
from typing import Any

from services.chat_context_note import build as context_note
from services.chat_mode import SMALL_TALK_PROMPT, is_skip
from services.vv_baseline import announce_ready, load, public, ready

logger = logging.getLogger(__name__)

OPENER = {
    "en": "What's been on your mind lately?",
    "pl": "Co Ci ostatnio chodzi po głowie?",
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
    "en": "A short chat comes first, so later takes are compared with your own voice.",
    "pl": "Najpierw krótka rozmowa, żeby późniejsze nagrania porównać z Twoim głosem.",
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


def reply(database: Any, user_id: str, question: str, history: list,
          language: str, *, topic: str | None, session_has_recording: bool) -> dict | None:
    """Step 4. The small-talk reply, or None when this turn is not small talk."""
    from services.chat_mode import resolve
    from services.vv_baseline import has_earlier_takes, listener_for

    record = load(database, user_id)
    if record is None:
        record = {"speech_seconds": 0.0, "cues": {}, "appraisal": False, "ready_announced": False, "listeners": {}}
    mode = resolve(
        has_baseline=ready(record),
        session_has_recording=session_has_recording,
        appraisal=bool(record.get("appraisal")),
        question=question,
        has_earlier_takes=has_earlier_takes(database, user_id),
    )
    if mode != "small_talk":
        return None
    view = public(record)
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
    return {
        "answer": text,
        "row_metadata": {"chat_mode": "small_talk", "vv_warmup": view, "context_note": note},
    }

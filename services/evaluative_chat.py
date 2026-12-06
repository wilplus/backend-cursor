"""Evaluative mode (N718, step 7).

Before any evaluation, one question: who is listening, and in what
setting. Two or three examples, from the topic when there is one.
One tiny follow-up if the answer is vague. The answer is remembered
per presentation. Then the reply looks through that listener's eyes.
"""
from __future__ import annotations

from typing import Any

from services.chat_context_note import build as context_note
from services.chat_mode import EVALUATIVE_PROMPT
from services.vv_baseline import listener_for, load, remember_listener

ASK = {
    "en": "Who will be listening, and where? For example a trade-show stage, or one-on-one in a bookshop.",
    "pl": "Kto będzie słuchał i gdzie? Na przykład scena na targach, albo rozmowa w księgarni.",
}
FOLLOW = {
    "en": "Can you name the person and the place?",
    "pl": "Możesz nazwać osobę i miejsce?",
}


def examples(topic: str | None, language: str) -> str:
    """Step 7. Two examples, the first one using the topic when it is known."""
    subject = (topic or "").strip()
    if language == "pl":
        if subject and subject.lower() != "none yet":
            return f"Na przykład scena na targach o {subject}, albo rozmowa w księgarni."
        return "Na przykład scena na targach, albo rozmowa w księgarni."
    if subject and subject.lower() != "none yet":
        return f"For example a trade-show stage about {subject}, or one-on-one in a bookshop."
    return "For example a trade-show stage, or one-on-one in a bookshop."


def _vague(text: str) -> bool:
    """Step 7. An answer that does not yet name a person and a place."""
    words = [word for word in (text or "").split() if word.strip(".,!?")]
    return len(words) < 4


def question(topic: str | None, language: str) -> str:
    """Step 7. The one required question, with its examples."""
    if language == "pl":
        return "Kto będzie słuchał i gdzie? " + examples(topic, language)
    return "Who will be listening, and where? " + examples(topic, language)


def reply(database: Any, user_id: str, question_text: str, history: list,
          language: str, *, topic: str | None, presentation_id: str) -> dict | None:
    """Step 7. Ask the listener question, or None once it is answered clearly.

    None means the ordinary coach should answer, with the evaluative prompt.
    The turn that asked whether it is working is not itself the answer.
    """
    record = load(database, user_id) or {}
    known = listener_for(record, presentation_id)
    note = context_note(
        topic, (known or {}).get("listener"), (known or {}).get("setting"), history or [],
    )
    if known and str(known.get("setting") or "").strip():
        return None
    if known and known.get("followup"):
        remember_listener(
            database, user_id, presentation_id,
            str(known.get("listener") or ""), question_text, followup=True,
        )
        return None
    if known:
        if _vague(question_text):
            remember_listener(database, user_id, presentation_id, question_text, "", followup=True)
            text = FOLLOW.get(language, FOLLOW["en"])
        else:
            remember_listener(database, user_id, presentation_id, question_text, question_text)
            return None
    else:
        remember_listener(database, user_id, presentation_id, "", "", asked=True)
        text = question(topic, language)
    return {
        "answer": text,
        "row_metadata": {"chat_mode": "evaluative", "context_note": note},
        "evaluative_prompt": EVALUATIVE_PROMPT,
    }

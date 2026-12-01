"""Coaching modes for ordinary conversation and practice."""
from __future__ import annotations

import re

_SKIP = {
    "skip", "next", "pass", "pomiń", "pomin", "dalej",
}
_EVALUATIVE = re.compile(
    r"\b(is it working|is this working|would they buy|would the listener|"
    r"czy to działa|czy to dziala|czy kupi|czy słuchacz|czy sluchacz)\b",
    re.IGNORECASE,
)


def is_skip(text: str) -> bool:
    """Step 4. The speaker passed on this question."""
    word = (text or "").strip().lower().strip(".!?…")
    return word in _SKIP


def asks_evaluative(text: str) -> bool:
    """Step 3. The speaker asked whether it is working, or whether they would buy."""
    return bool(_EVALUATIVE.search(text or ""))


def resolve(*, appraisal: bool, question: str) -> str:
    """An explicit audience question takes precedence over appraisal practice."""
    if asks_evaluative(question):
        return "evaluative"
    return "appraisal" if appraisal else "coach"


APPRAISAL_PROMPT = (
    "In appraisal practice, work with the speaking moment and an obstacle or resource "
    "the speaker has actually named. Offer one manageable action or a short example. "
    "If the missing detail would change the advice, ask one focused question and use "
    "earlier answers. Avoid generic breathing or pacing tips. No scores and no digits."
)

EVALUATIVE_PROMPT = (
    "You are in evaluative mode. Speak through the listener's eyes: what was "
    "said, and how it would land on that person in that setting. No scores and no digits."
)

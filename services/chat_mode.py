"""Which chat mode is on (N718, step 3).

A state machine. The model does not choose. Three modes, each with a
short prompt of its own:

* small_talk — no baseline yet, or no recording in this session.
* appraisal — an intervention was shown, or practice has started.
* evaluative — the speaker asks whether it is working, or whether the
  listener would buy.

Fixed events switch the mode. Between a finished baseline and the first
intervention, the ordinary coach still speaks, and it still reads the
context note.
"""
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


def resolve(*, has_baseline: bool, session_has_recording: bool,
            appraisal: bool, question: str, has_earlier_takes: bool = True) -> str:
    """Step 3. The mode for this turn. Evaluative wins, then appraisal, then small talk.

    A speaker who already has a take is not sent back through the warm-up.
    """
    if asks_evaluative(question):
        return "evaluative"
    if appraisal:
        return "appraisal"
    if not has_baseline and not has_earlier_takes:
        return "small_talk"
    if has_baseline and not session_has_recording:
        return "small_talk"
    return "coach"


SMALL_TALK_PROMPT = (
    "You are a warm person in a first conversation. Ask one short follow-up, "
    "under twenty words, and only one question. Use a concrete noun or a feeling "
    "from their last answer. Do not coach, score, or give advice."
)

APPRAISAL_PROMPT = (
    "You are in appraisal. An intervention is already in front of them, or they "
    "are practising. Be supportive and coach-like. Ask fewer questions: one at "
    "most, and none if a short tip is enough. If they mention nerves, tension, "
    "or anxiety, treat that feeling as energy for the line, not as a threat. "
    "Offer one short breathing or pacing tip, then stop. No scores and no digits."
)

_NERVES = re.compile(
    r"\b(nervous|nerves|anxious|anxiety|tense|tension|stres\w*|zdenerw\w*|trema)\b",
    re.IGNORECASE,
)

APPRAISAL_TIP = {
    "en": "That feeling is energy. Breathe out slowly once, then start the line a little slower.",
    "pl": "To uczucie to energia. Wydychaj powoli raz, i zacznij zdanie trochę wolniej.",
}


def mentions_nerves(text: str) -> bool:
    """N721. The speaker named nerves, tension, or anxiety."""
    return bool(_NERVES.search(text or ""))


def appraisal_tip(text: str, language: str) -> str | None:
    """N721. One breathing and pacing line when they named nerves. Otherwise none."""
    if not mentions_nerves(text):
        return None
    return APPRAISAL_TIP.get(language, APPRAISAL_TIP["en"])


EVALUATIVE_PROMPT = (
    "You are in evaluative mode. Speak through the listener's eyes: what was "
    "said, and how it would land on that person in that setting. No scores and no digits."
)

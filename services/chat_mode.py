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
    "are practising. Be supportive. Ask less. Stay with what they are trying."
)

EVALUATIVE_PROMPT = (
    "You are in evaluative mode. Speak through the listener's eyes: what was "
    "said, and how it would land on that person in that setting. No scores and no digits."
)

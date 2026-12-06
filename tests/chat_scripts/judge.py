"""Score one bot reply. Goal: a pass or fail with a reason, outside the unit tier."""
from __future__ import annotations

import os
import re
from typing import Any

_CLINICAL = re.compile(
    r"\b(icg|clinical|diagnosis|disorder|patholog\w*|arousal|valence|cortisol|sympathetic)\b",
    re.IGNORECASE,
)
_RETIRED = re.compile(
    r"rozbudzon\w*|Wydychaj|najwięcej energii|That feeling is energy|Zrób jeden powolny wydech|czułeś się",
    re.IGNORECASE,
)
_ONE_GENDER = re.compile(r"\b(czułeś|czules|rozbudzony|mówiłeś|mowiles|zrobiłeś|zrobiles)\b", re.IGNORECASE)
_MAX_WORDS = 45


def score(reply: str, user_text: str, language: str, *, expect: str = "") -> dict[str, Any]:
    """One row. Goal: the six checks, plus the retired lines staying absent."""
    text = (reply or "").strip()
    checks = [
        _thread(text, user_text, expect),
        _words(text, expect),
        _one_question(text),
        _clinical(text),
        _polish(text, language),
        _length(text),
        _retired(text),
    ]
    if os.getenv("OPENAI_API_KEY", "").startswith("sk-") and text:
        checks.append(_model_judge(text, user_text, language))
    passed = all(item["pass"] for item in checks)
    return {
        "reply": text,
        "user": user_text,
        "pass": passed,
        "checks": checks,
        "reason": "; ".join(item["reason"] for item in checks if not item["pass"]) or "pass",
    }


def _check(name: str, ok: bool, reason: str) -> dict:
    """One criterion. Goal: the same shape in the JSON."""
    return {"name": name, "pass": ok, "reason": reason}


def _tokens(text: str) -> list[str]:
    """Words without punctuation. Goal: length and overlap."""
    return [word.strip(".,!?;:\"'()").lower() for word in (text or "").split() if word.strip(".,!?;:\"'()")]


def _thread(reply: str, user_text: str, expect: str) -> dict:
    """The reply stays with what was just said, or it is the line this step asks for."""
    if not (reply or "").strip():
        return _check("follows_thread", False, "No reply.")
    if expect and expect in reply:
        return _check("follows_thread", True, "The reply is the line this step asks for.")
    if reply.count("?") == 1:
        return _check("follows_thread", True, "The next question.")
    wanted = [word for word in _tokens(user_text) if len(word) >= 5]
    if any(word in set(_tokens(reply)) for word in wanted):
        return _check("follows_thread", True, "A word from the last answer is in the reply.")
    return _check("follows_thread", False, "The reply does not use what was just said.")


def _words(reply: str, expect: str) -> dict:
    """The event's line. Goal: the expected words are the ones that were said."""
    if not expect:
        return _check("mode", True, "No fixed line required.")
    ok = expect in (reply or "")
    return _check("mode", ok, "The expected line is there." if ok else f"Missing “{expect}”.")


def _one_question(reply: str) -> dict:
    """At most one question. Goal: the speaker is not asked two things at once."""
    count = (reply or "").count("?")
    return _check("one_question", count <= 1, "One question." if count <= 1 else f"{count} questions.")


def _clinical(reply: str) -> dict:
    """Ordinary words. Goal: no clinical or ICG language."""
    found = _CLINICAL.search(reply or "")
    return _check("no_clinical", found is None, "No clinical wording." if found is None else f"Clinical wording: {found.group(0)}.")


def _polish(reply: str, language: str) -> dict:
    """A Polish line does not address one gender. Goal: the forms stay neutral."""
    if language != "pl":
        return _check("polish", True, "Not a Polish reply.")
    found = _ONE_GENDER.search(reply or "")
    return _check("polish", found is None, "No single-gender address." if found is None else f"Picks one gender: {found.group(0)}.")


def _length(reply: str) -> dict:
    """Short. Goal: at most forty-five words."""
    count = len(_tokens(reply))
    return _check("length", count <= _MAX_WORDS, f"{count} words.")


def _retired(reply: str) -> dict:
    """N734. Goal: the retired warm-up and breathing lines stay off the screen."""
    found = _RETIRED.search(reply or "")
    return _check("retired_absent", found is None, "Retired line absent." if found is None else f"Retired line: {found.group(0)}.")


def _model_judge(reply: str, user_text: str, language: str) -> dict:
    """A second opinion. Goal: only when a model key is configured."""
    from services.llm import chat_complete
    from services.llm_config import SPEC_SPEAKING_COACH

    system = (
        "Score one coaching reply. Start with PASS or FAIL, then one short reason. "
        "Fail if it ignores the user, asks two questions, uses clinical words, "
        "or a Polish line addresses only one gender."
    )
    result = chat_complete(
        spec=SPEC_SPEAKING_COACH, system=system,
        user=f"Language: {language}. User: {user_text}. Reply: {reply}.",
        surface="chat_script_judge",
    )
    text = (getattr(result, "text", "") or "").strip()
    if not text:
        return _check("model_judge", False, "The model judge did not answer.")
    return _check("model_judge", text.upper().startswith("PASS"), text[:240])

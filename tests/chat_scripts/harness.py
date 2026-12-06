"""Drive the live chat services with six personas.

Goal: the introduction, the evaluative question, and an appraisal reply,
each judged. The retired warm-up questions are checked absent.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from tests.chat_scripts.judge import score

NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)
CHAT = "script-chat"

_EN = (
    ("What are you speaking about?", "I'll be on stage tomorrow. I'm talking about booking tools for libraries."),
    ("Who will be in the audience?", "City librarians."),
    ("Who are you speaking to about this?", "City librarians."),
    ("Where will you be speaking?", "On the main stage at the trade show."),
    ("What do you want them to take away?", "That the booking tool saves them time."),
    ("What kind of talk is it?", "A short conference talk."),
    ("How much time will you have", "Ten minutes."),
    ("How does speaking to them feel", "I feel nervous about the buyers."),
    ("When will you speak?", "No date yet."),
    ("How ready do you feel", "I feel ready."),
)
_PL = (
    ("O czym będziesz mówić?", "Jutro będę mówić na scenie o narzędziach do rezerwacji w bibliotekach."),
    ("Kto będzie na widowni?", "Bibliotekarki z sieci miejskiej."),
    ("W jakiej sytuacji", "Na głównej scenie targów."),
    ("Co chcesz, żeby zapamiętali?", "Że narzędzie oszczędza im czas."),
    ("Jaki to rodzaj wystąpienia?", "Krótka prelekcja."),
    ("Ile czasu będziesz mieć", "Dziesięć minut."),
    ("Jak się teraz czujesz", "Czuję się spięta przed słuchaczami."),
    ("Kiedy występujesz?", "Nie mam terminu."),
    ("Na ile czujesz", "Gotowa."),
)
_TERSE = (
    ("What are you speaking about?", "Library hours."),
    ("Who are you speaking to", "Librarians."),
    ("Where will you be speaking?", "A small room."),
    ("What do you want them to take away?", "Longer hours."),
    ("What kind of talk is it?", "A team update."),
    ("How much time", "Five minutes."),
    ("How does speaking", "Fine."),
    ("When will you speak?", "No date yet."),
    ("How ready", "Ready."),
)
_RAMBLE = (
    ("What are you speaking about?",
     "My dog stole a bicycle bell yesterday. I'll be on stage talking about booking tools for libraries."),
)


def _line(question: str, table: tuple) -> str:
    """The persona's next line. Goal: answer the question that was just asked."""
    for needle, line in table:
        if needle in question:
            return line
    return "City librarians." if "Who" in question or "Kto" in question else "Ten minutes."


class Store:
    """One baseline row. Goal: the reads the evaluative question makes, with fields merged."""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def get_user_vv_baseline(self, user_id: str) -> dict | None:
        """The stored row, or none."""
        row = self.rows.get(str(user_id))
        return dict(row) if isinstance(row, dict) else None

    def upsert_user_vv_baseline(self, user_id: str, record: dict) -> bool:
        """Merge one write into the row."""
        self.rows.setdefault(str(user_id), {}).update(record)
        return True


def _intro(persona: str, language: str, table: tuple, turns: int = 10) -> list[dict]:
    """Walk the introduction. Goal: one question per turn, up to the handoff."""
    from services.speaking_setup import initial_introduction, introduction_reply

    saved = initial_introduction(language)
    rows = []
    previous = ""
    for turn in range(1, turns + 1):
        user = "hi" if turn == 1 else _line(previous, table)
        reply = introduction_reply(user, CHAT, saved, language, now=NOW)
        text = str(reply.get("answer") or "")
        expect = ""
        if "on stage" in user or "na scenie" in user:
            expect = "Who will be in the audience?" if language == "en" else "Kto będzie na widowni?"
        elif user in {"I feel ready.", "Gotowa."}:
            expect = "Introduction complete" if language == "en" else "Wprowadzenie gotowe"
        judged = score(text, "" if turn == 1 else user, language, expect=expect)
        judged.update(persona=persona, turn=turn, kind="reply")
        rows.append(judged)
        saved = (reply.get("row_metadata") or {}).get("speaking_setup") or saved
        previous = text
        if saved.get("coaching_started") or saved.get("step") in {"ready", "practice"}:
            break
    return rows


def _evaluative() -> list[dict]:
    """Ask who is listening, then give the answer. Goal: the question is asked once."""
    from services.evaluative_chat import reply

    store = Store()
    user = "evaluative"
    rows = []
    first = reply(store, user, "Is it working?", [], "en", topic="booking tools", presentation_id="talk")
    judged = score(str((first or {}).get("answer") or ""), "Is it working?", "en",
                   expect="Who will be listening, and where?")
    judged.update(persona="evaluative_listener", turn=1, kind="reply")
    rows.append(judged)
    second = reply(
        store, user, "Marta at the bookshop counter", [], "en",
        topic="booking tools", presentation_id="talk",
    )
    text = str((second or {}).get("answer") or "")
    judged = score(text, "Marta at the bookshop counter", "en", expect="")
    if text:
        judged["pass"] = False
        judged["reason"] = "The listener question was asked again."
        judged["checks"].append({"name": "asked_once", "pass": False, "reason": judged["reason"]})
    else:
        judged["checks"].append({"name": "asked_once", "pass": True, "reason": "The answer was kept."})
        note = ""
        from services.chat_context_note import build
        from services.vv_baseline import listener_for, load
        known = listener_for(load(store, user) or {}, "talk") or {}
        note = build("booking tools", known.get("listener"), known.get("setting"),
                     [{"content": "Marta at the bookshop counter"}])
        if "Marta" not in note or "booking tools" not in note:
            judged["pass"] = False
            judged["reason"] = "The context note dropped the listener or the topic."
        else:
            judged["pass"] = True
            judged["reason"] = "pass"
    judged.update(persona="evaluative_listener", turn=2, kind="reply")
    rows.append(judged)
    vague = reply(store, "vague", "Is this working?", [], "pl", topic="premiera", presentation_id="talk")
    follow = reply(store, "vague", "ludzie", [], "pl", topic="premiera", presentation_id="talk")
    judged = score(str((follow or {}).get("answer") or ""), "ludzie", "pl",
                   expect="Możesz nazwać osobę i miejsce?")
    if not vague:
        judged["pass"] = False
        judged["reason"] = "The first evaluative turn did not ask."
    judged.update(persona="evaluative_listener", turn=3, kind="reply")
    rows.append(judged)
    return rows


def _appraisal() -> list[dict]:
    """A speaker names nerves after a practice line. Goal: no retired breathing tip."""
    from services.chat_practice import RESOLUTION, appraisal_reply, sign_bot_metadata

    user = "nervous"
    reply_id = str(uuid4())
    meta = {RESOLUTION: {"outcome": "awaiting_appraisal", "reply_id": reply_id}}
    sign_bot_metadata(user, reply_id, meta)
    row = {"role": "bot", "kind": "text", "client_id": reply_id, "metadata": meta}
    rows = []
    for turn, (line, language) in enumerate((
        ("I'm nervous and this still feels harder.", "en"),
        ("Mam tremę i jest tak samo trudno.", "pl"),
    ), start=1):
        result = appraisal_reply(line, [row], user, language)
        text = result[0] if isinstance(result, tuple) else ""
        expect = "Thanks for saying how it feels" if language == "en" else "Dzięki, że mówisz"
        judged = score(text, line, language, expect=expect)
        judged.update(persona="nervous_speaker", turn=turn, kind="reply")
        rows.append(judged)
    return rows


def _lock() -> dict:
    """N734. Goal: a new speaker is not held back from a Take."""
    from services.vv_baseline import screen
    from types import SimpleNamespace

    locked = screen(SimpleNamespace(), "new")["recording_locked"]
    ok = locked is False
    return {
        "persona": "new_speaker", "turn": 0, "kind": "lock", "reply": "", "user": "",
        "pass": ok, "reason": "Recording is not locked." if ok else "Recording is still locked.",
        "checks": [{"name": "recording_lock", "pass": ok, "reason": ""}],
    }


def play() -> list[dict[str, Any]]:
    """Every persona. Goal: the rows of one run."""
    rows = [_lock()]
    rows += _intro("anxious_first_timer", "en", _EN)
    rows += _intro("terse_answerer", "en", _TERSE, turns=8)
    rows += _intro("off_topic_rambler", "en", _RAMBLE + _EN[1:])
    rows += _intro("confident_speaker", "en", _EN, turns=8)
    rows += _intro("polish_speaker", "pl", _PL)
    rows += _evaluative()
    rows += _appraisal()
    return rows

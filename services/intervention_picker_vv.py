"""The intervention picker, phase 1: one written support for one trembling spot (N782, N785).

The ladders are data. Phases 2 and 3 are off, so a step that needs them is
skipped. The cause is the reviewer's label once there is one, otherwise the
cause picker's suggestion. No cause, and "can't tell", are unclear: the
plain retry. One spot per Take, one support, at most three failures.

The check uses ``cause_picker_vv.measure``. It does not keep a second set of
measures. For breath/pause the pause is read at the cause picker's spot.

Nothing here reaches a speaker (AC-9): not a measure, not a cause, not a
decision. The sentence that may later be shown is a separate field. An edit
teaches later drafts. It does not change a sentence already sent (N785).
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from typing import Any, Optional

from services.refusal import Refusal

logger = logging.getLogger(__name__)

LADDER_VERSION = "tremble-ladder-1"
# The speaker's chat practice (N790 item 5). Its rows are kept here and
# never replayed by the per-Take ladder.
PRACTICE_VERSION = "practice-chat-1"
# Private founder proposals and checks must never advance a speaker's ladder.
FRAGMENT_VERSION = "intervention-fragments-1"
# Bump when the writer rules or which examples it may see change (N782 item 15).
WRITER_VERSION = "tremble-writer-1"
PHASES_ON = frozenset({1})
MAX_FAILURES = 3
# Provisional. The founder sets it from blind marks (N782 item 8).
STEADIER_MOVE = 0.10
SAMPLE_FIRST = 50
SAMPLE_EVERY = 20
PLAIN_RETRY = "Try that line again"
OFFER_NOW = "Want to try it now?"
AFTER_SKIP = "Next Take, then."

CAUSES = ("breath_and_pause", "hard_word", "searching")
UNCLEAR = "unclear"
CANT_TELL = "can't tell"
SUPPORTS = ("coaching", "rephrase", "praise", "plain_retry", "easier")
CARD_KINDS = ("easier", "coaching", "rephrase", "praise")
SURFACES = {
    "coaching": "tremble_coaching",
    "rephrase": "tremble_rephrase",
    "praise": "tremble_praise",
    "easier": "tremble_easier_word",
}
DECISIONS = ("praise", "no_credit", "next_step", "wait", "left", "improved_later")
STATUSES = ("open", "stopped", "left", "ended")

_BREATH = (
    {"phase": 1, "support": "coaching", "did_it": "pause_before_target"},
    {"phase": 1, "support": "rephrase", "did_it": "split_with_sentence_end"},
    {"phase": 2, "support": "special", "did_it": ""},
)
_SEARCH = (
    {"phase": 1, "support": "coaching", "did_it": "hesitation_within_usual"},
    {"phase": 1, "support": "rephrase", "did_it": "simpler_wording"},
    {"phase": 2, "support": "special", "did_it": ""},
)
_HARD_EASIER = (
    {"phase": 1, "support": "rephrase", "did_it": "new_word_in_old_out"},
    {"phase": 1, "support": "coaching", "did_it": "slower_and_no_filler"},
    {"phase": 2, "support": "special", "did_it": ""},
)
_HARD_NONE = (
    {"phase": 1, "support": "coaching", "did_it": "slower_and_no_filler"},
    {"phase": 2, "support": "special", "did_it": ""},
    {"phase": 2, "support": "special", "did_it": ""},
)
_UNCLEAR = (
    {"phase": 1, "support": "plain_retry", "did_it": "target_line_present"},
)
_FALLBACK = {
    ("breath_and_pause", "coaching"): "Take a breath before this line.",
    ("breath_and_pause", "praise"): "You left the gap.",
    ("hard_word", "coaching"): "Say it slower, every sound clear.",
    ("hard_word", "praise"): "You landed the word.",
    ("searching", "coaching"): "Start with 'growth'.",
    ("searching", "praise"): "You found the line.",
    ("unclear", "plain_retry"): PLAIN_RETRY,
}
_GAP_MEASURE = {
    "sentence_end": "sentence_gap",
    "comma": "comma_gap",
    "mid_sentence": "mid_sentence_gap",
}
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*", re.UNICODE)
SPEAKER_KEYS = (
    "did_it", "steadier", "decision", "ladder_version", "writer_version",
    "suggestion", "also_heard", "measures", "measure", "breath_and_pause",
    "hard_word", "searching", "control", "sampled", "failures", "credited",
    "cause_pick", "rules_version",
)
_LADDER_TABLE = "tremble_ladder_rows"
_DRAFT_TABLE = "tremble_drafts"
_ACCEPT_TABLE = "tremble_writer_accepts"


def decide(did_it: str, steadier: str) -> str:
    """The what-next table. Can't tell waits. Anything else is one of the four."""
    if did_it not in ("yes", "no") or steadier not in ("yes", "no"):
        return "wait"
    if steadier == "yes" and did_it == "yes":
        return "praise"
    if steadier == "yes":
        return "no_credit"
    return "next_step"


def is_control(take_id: str) -> bool:
    """One Take in ten, from the Take id, so a test can name it. Not random."""
    digest = hashlib.sha256(f"tremble-control-1:{take_id}".encode()).digest()
    return int.from_bytes(digest[:2], "big") % 10 == 0


def is_sampled(index: int) -> bool:
    """The first 50 tries, then 1 in 20. The screen that asks is not in this PR."""
    if index < SAMPLE_FIRST:
        return True
    return (index - SAMPLE_FIRST) % SAMPLE_EVERY == 0


def cause_of(label: Any, suggestion: Any) -> str:
    """The reviewer's label wins. "can't tell" and no cause are unclear."""
    text = str(label or "").strip()
    if text in CAUSES:
        return text
    if text in (CANT_TELL, "cant_tell", "can’t tell"):
        return UNCLEAR
    suggested = str(suggestion or "").strip()
    if suggested in CAUSES:
        return suggested
    return UNCLEAR


def easier_word(facts: Optional[dict]) -> Optional[str]:
    """A name, a number, or a term from their slides is not an easier word."""
    source = facts if isinstance(facts, dict) else {}
    hard_value = source.get("hard_word")
    hard = hard_value if isinstance(hard_value, dict) else {}
    if hard.get("name") or hard.get("number") or hard.get("term"):
        return None
    facts = source
    word = str(facts.get("easier_word") or "").strip()
    if not word or word.casefold() == "none":
        return None
    return word


def steps_for(cause: str, facts: Optional[dict], phases: frozenset) -> list[dict]:
    raw: tuple[dict[str, object], ...]
    if cause == "breath_and_pause":
        raw = _BREATH
    elif cause == "searching":
        raw = _SEARCH
    elif cause == "hard_word":
        raw = _HARD_EASIER if easier_word(facts) else _HARD_NONE
    else:
        raw = _UNCLEAR
    return [dict(step) for step in raw if step["phase"] in phases]


def suitable(facts: Optional[dict], *, labeled: bool) -> bool:
    """The line is found, it is not the first word, and a lead-in exists.

    A label, or a cause that passed its cutoffs, is also required. No cause
    has no cutoff: the line checks alone let the plain retry out.
    """
    facts = facts or {}
    if not str(facts.get("target_line") or "").strip():
        return False
    if facts.get("first_word"):
        return False
    if not str(facts.get("lead_in") or "").strip():
        return False
    if labeled or facts.get("cause_passed"):
        return True
    return not facts.get("suggestion")


def apply(state: dict, event: str, *, decision: Optional[str] = None,
          step_count: int = 1, take_id: Optional[str] = None,
          support: Optional[str] = None, sent: bool = False,
          did_it_means: Optional[str] = None) -> dict:
    """One event. A skip is never a failure. Three failures, or no step left, leaves the spot."""
    state = {
        "spot_id": state.get("spot_id"),
        "cause": state.get("cause"),
        "status": state.get("status") or "open",
        "step": int(state.get("step") or 0),
        "failures": int(state.get("failures") or 0),
        "skips": int(state.get("skips") or 0),
        "supports": int(state.get("supports") or 0),
        "rehearsed": bool(state.get("rehearsed")),
        "awaiting": bool(state.get("awaiting")),
        "held": bool(state.get("held")),
        "pending_support": state.get("pending_support"),
        "pending_did_it": state.get("pending_did_it"),
        "stopped_take": state.get("stopped_take"),
        "facts": state.get("facts") or {},
        "moment_id": state.get("moment_id"),
        "slide": state.get("slide"),
        "sentence": state.get("sentence"),
        "spot_at": state.get("spot_at"),
    }
    if event == "rehearsal":
        state["rehearsed"] = True
        state["status"] = "open"
        state["awaiting"] = False
        return state
    if event == "support":
        state["awaiting"] = bool(sent) and support != "praise"
        state["pending_support"] = support
        state["pending_did_it"] = did_it_means
        state["supports"] += 0 if support == "praise" else 1
        state["status"] = "open"
        return state
    if event == "skip":
        state["skips"] += 1
        state["awaiting"] = False
        if state["skips"] >= 2:
            state["skips"] = 0
            state["step"] += 1
            if state["step"] >= step_count:
                state["status"] = "left"
        return state
    if event == "check":
        state["awaiting"] = False
        if decision in ("praise", "no_credit"):
            state["status"] = "stopped"
            state["stopped_take"] = take_id
        elif decision == "wait":
            state["awaiting"] = True
        elif decision == "next_step":
            state["failures"] += 1
            state["step"] += 1
            if state["failures"] >= MAX_FAILURES or state["step"] >= step_count:
                state["status"] = "left"
            else:
                state["status"] = "open"
        elif decision == "left":
            state["status"] = "left"
        return state
    if event == "hold":
        state["held"] = decision != "wait"
        if decision == "improved_later":
            state["status"] = "ended"
        elif decision == "wait":
            state["status"] = "stopped"
        else:
            state["status"] = "ended"
        return state
    return state


def replay(rows: list[dict], phases: frozenset = PHASES_ON) -> dict[str, dict]:
    states: dict[str, dict] = {}
    for row in rows:
        spot_id = str(row.get("spot_id") or "")
        if not spot_id or row.get("ladder_version") in (PRACTICE_VERSION, FRAGMENT_VERSION):
            continue
        state = states.get(spot_id) or {
            "spot_id": spot_id, "cause": row.get("cause"), "status": "open",
            "facts": row.get("facts") or {}, "moment_id": row.get("moment_id"),
            "slide": row.get("slide"), "sentence": row.get("sentence"),
            "spot_at": row.get("spot_at"),
        }
        if row.get("cause") in (*CAUSES, UNCLEAR) and not state.get("cause"):
            state["cause"] = row["cause"]
        if row.get("facts"):
            state["facts"] = row["facts"]
        count = len(steps_for(str(state.get("cause") or UNCLEAR), state.get("facts"), phases))
        states[spot_id] = apply(
            state, str(row.get("kind") or ""), decision=row.get("decision"),
            step_count=count, take_id=row.get("take_id"), support=row.get("support"),
            sent=bool(row.get("sent")), did_it_means=row.get("did_it_means"),
        )
    return states


def _blank(spot_id: str, cause: str, facts: dict, tremble: dict) -> dict:
    return {
        "spot_id": spot_id, "cause": cause, "status": "open", "step": 0,
        "failures": 0, "skips": 0, "supports": 0, "rehearsed": False,
        "awaiting": False, "held": False, "facts": facts,
        "moment_id": tremble.get("moment_id") or tremble.get("id"),
        "slide": facts.get("slide"), "sentence": facts.get("sentence"),
        "spot_at": tremble.get("spot_at"),
    }


def _spot_id(tremble: dict, facts: dict) -> str:
    named = str(tremble.get("spot_id") or "").strip()
    if named:
        return named
    slide, sentence = facts.get("slide"), facts.get("sentence")
    if slide is not None and sentence is not None:
        return f"{slide}:{sentence}"
    return str(tremble.get("id") or "")


def _pick_tremble(trembles: list[dict], states: dict[str, dict]) -> Optional[dict]:
    free = []
    for tremble in trembles:
        found = tremble.get("facts")
        facts = found if isinstance(found, dict) else {}
        spot_id = _spot_id(tremble, facts)
        state = states.get(spot_id)
        if state and state.get("status") in ("stopped", "left", "ended"):
            continue
        if tremble.get("trembles", True) is False:
            continue
        free.append(tremble)
    opening = [item for item in free if item.get("opening")]
    if opening:
        return opening[0]
    if not free:
        return None
    return max(free, key=lambda item: float(item.get("strength") or 0))


def _support_choice(state: dict, take_id: str, phases: frozenset) -> dict:
    cause = str(state.get("cause") or UNCLEAR)
    facts = state.get("facts") or {}
    steps = steps_for(cause, facts, phases)
    base = {
        "action": "support", "spot_id": state["spot_id"], "cause": cause,
        "moment_id": state.get("moment_id"), "slide": state.get("slide"),
        "sentence": state.get("sentence"), "spot_at": state.get("spot_at"),
        "facts": facts, "ladder_version": LADDER_VERSION,
        "writer_version": WRITER_VERSION, "status": state.get("status") or "open",
        "failures": state.get("failures") or 0,
    }
    if cause == "searching" and not state.get("rehearsed"):
        return {**base, "action": "rehearsal", "kind": "rehearsal", "step": 0,
                "support": None, "did_it_means": "", "sent": False, "control": False,
                "text": None, "suitable": False}
    step_index = int(state.get("step") or 0)
    if step_index >= len(steps) or int(state.get("failures") or 0) >= MAX_FAILURES:
        return {**base, "action": "left", "kind": "check", "step": step_index,
                "support": None, "did_it_means": "", "sent": False, "control": False,
                "text": None, "decision": "left", "status": "left", "suitable": False}
    step = steps[step_index]
    support = step["support"]
    did_it = step["did_it"]
    control = False
    if support != "plain_retry" and is_control(take_id):
        support = "plain_retry"
        did_it = "target_line_present"
        control = True
    labeled = bool(facts.get("labeled"))
    ok = suitable(facts, labeled=labeled)
    text = _line(cause, support, facts)
    return {**base, "kind": "support", "step": step_index, "support": support,
            "did_it_means": did_it, "sent": ok, "control": control, "text": text,
            "suitable": ok, "offer": OFFER_NOW, "after_skip": AFTER_SKIP}


def choose(trembles: list[dict], history: list[dict], *, take_id: str,
           phases: frozenset = PHASES_ON) -> dict:
    """The spot still open first, else the opening, else the strongest tremble."""
    states = replay(history, phases)
    awaiting = [item for item in states.values() if item.get("status") == "open" and item.get("awaiting")]
    if awaiting:
        spot = awaiting[0]
        return {"action": "check", "spot_id": spot["spot_id"], "cause": spot.get("cause"),
                "support": spot.get("pending_support"), "did_it_means": spot.get("pending_did_it"),
                "facts": spot.get("facts") or {}, "moment_id": spot.get("moment_id"),
                "spot_at": spot.get("spot_at"), "step": spot.get("step"),
                "ladder_version": LADDER_VERSION}
    opens = [item for item in states.values() if item.get("status") == "open" and not item.get("awaiting")]
    if opens:
        return _support_choice(opens[0], take_id, phases)
    tremble = _pick_tremble(trembles, states)
    if tremble is None:
        return {"action": "none", "ladder_version": LADDER_VERSION}
    facts = dict(tremble.get("facts") or {})
    label = tremble.get("label")
    facts["labeled"] = bool(label) and str(label).strip() not in ("", CANT_TELL, "cant_tell")
    facts["suggestion"] = tremble.get("suggestion")
    cause = cause_of(label, tremble.get("suggestion"))
    state = _blank(_spot_id(tremble, facts), cause, facts, tremble)
    return _support_choice(state, take_id, phases)


def _tokens(text: str) -> list[str]:
    return [item.casefold() for item in _WORD.findall(str(text or ""))]


def _word_text(word: dict) -> str:
    return str(word.get("word") or word.get("text") or "")


def _find_line(words: list[dict], line: str) -> Optional[int]:
    wanted = _tokens(line)
    if not wanted:
        return None
    have = [_tokens(_word_text(word)) for word in words]
    flat: list[tuple[int, str]] = []
    for index, parts in enumerate(have):
        for part in parts:
            flat.append((index, part))
    tokens = [part for _, part in flat]
    for start in range(len(tokens) - len(wanted) + 1):
        if tokens[start:start + len(wanted)] == wanted:
            return flat[start][0]
    return None


def _contains(words: list[dict], line: str) -> bool:
    return _find_line(words, line) is not None


def _usual_reached(normal: Optional[dict], kind: str, seconds: float) -> str:
    from services.vv_baseline import MIN_SAMPLES

    measure_name = _GAP_MEASURE.get(kind or "", "mid_sentence_gap")
    usual = (normal or {}).get(measure_name)
    if not isinstance(usual, dict) or int(usual.get("n") or 0) < MIN_SAMPLES:
        return "cant_tell"
    middle = usual.get("middle")
    if not isinstance(middle, (int, float)):
        return "cant_tell"
    return "yes" if seconds + 1e-9 >= float(middle) else "no"


def _steadier(reference: Optional[dict]) -> str:
    if not isinstance(reference, dict):
        return "cant_tell"
    before, after = reference.get("before"), reference.get("after")
    if not isinstance(before, (int, float)) or not isinstance(after, (int, float)):
        return "cant_tell"
    spread = reference.get("spread")
    width = float(spread) if isinstance(spread, (int, float)) and float(spread) > 0 else 1.0
    if float(after) <= float(before) - STEADIER_MOVE * width:
        return "yes"
    return "no"


def check(words: list[dict], *, target: str, support: str, did_it_means: str,
          pauses: Any = None, normal: Optional[dict] = None,
          reference: Optional[dict] = None, spot_at: Any = None,
          drafted: str = "", old_word: str = "", new_word: str = "",
          before: Optional[dict] = None, try_index: int = 0,
          noisy: bool = False, too_short: bool = False, rewrote: bool = False,
          target_phrase_at: Any = None) -> dict:
    """Did it, and steadier. The lead-in is outside the window. The move into the line is the gap before it.

    ``target_phrase_at`` is the old exercise spot. Breath/pause does not use it.
    """
    del target_phrase_at
    reading = "cant_tell"
    window = None
    measured: dict = {}
    line_found = _find_line(words, target) if target else None
    if noisy or too_short or rewrote or line_found is None:
        reading = "cant_tell"
    else:
        length = max(1, len(_tokens(target)))
        breath = did_it_means == "pause_before_target"
        start = float(words[line_found]["start"])
        end = float(words[min(line_found + length - 1, len(words) - 1)]["end"])
        if breath and spot_at is not None:
            start = float(spot_at)
            if end <= start:
                following = [word for word in words if float(word.get("end") or 0) > start]
                end = float(following[0]["end"]) if following else start + 0.2
        window = {"start": start, "end": end}
        from services.cause_picker_vv import measure
        measured = measure(window, words, pauses, spot=window)
        reading = _did_it(
            did_it_means, measured, normal, words, drafted, old_word, new_word, before,
        )
    steadier = _steadier(reference)
    decision = decide(reading, steadier)
    return {
        "did_it": reading, "steadier": steadier, "decision": decision,
        "credited": decision == "praise", "sampled": is_sampled(try_index),
        "window_start": None if window is None else window["start"],
        "measures": measured, "line_found": line_found is not None,
        "support": support,
    }


def _did_it(means: str, measured: dict, normal: Optional[dict], words: list[dict],
            drafted: str, old_word: str, new_word: str, before: Optional[dict]) -> str:
    reader = _DID.get(means)
    if reader is None:
        return "cant_tell"
    return reader(measured, normal, words, drafted, old_word, new_word, before or {})


def _pause_did(measured, normal, words, drafted, old_word, new_word, before) -> str:
    del words, drafted, old_word, new_word, before
    gap = measured.get("gap") or {}
    return _usual_reached(normal, str(gap.get("kind") or ""), float(gap.get("seconds") or 0))


def _split_did(measured, normal, words, drafted, old_word, new_word, before) -> str:
    del normal, old_word, new_word, before
    if not drafted or not _contains(words, drafted):
        return "no"
    gaps = measured.get("gaps") if isinstance(measured.get("gaps"), list) else []
    if any(str(gap.get("kind")) == "sentence_end" for gap in gaps):
        return "yes"
    return "yes" if _sentence_end_in(words, drafted) else "no"


def _new_word_did(measured, normal, words, drafted, old_word, new_word, before) -> str:
    del measured, normal, drafted, before
    if not new_word:
        return "cant_tell"
    return "yes" if _contains(words, new_word) and not _contains(words, old_word) else "no"


def _slower_did(measured, normal, words, drafted, old_word, new_word, before) -> str:
    del normal, words, drafted, old_word, new_word
    hard = measured.get("hard_word") or {}
    after, earlier = hard.get("syllable_seconds"), before.get("syllable_seconds")
    if not isinstance(after, (int, float)) or not isinstance(earlier, (int, float)):
        return "cant_tell"
    filler = bool(hard.get("filler_directly_before"))
    was = bool(before.get("filler_directly_before"))
    if abs(float(after) - float(earlier)) < 1e-9 and filler != was:
        return "cant_tell"
    if float(after) > float(earlier) and not filler:
        return "yes"
    return "no"


def _hesitation_did(measured, normal, words, drafted, old_word, new_word, before) -> str:
    del words, drafted, old_word, new_word
    from services.vv_baseline import MIN_SAMPLES

    search = measured.get("search") or {}
    hesitation = search.get("hesitation_s")
    usual = (normal or {}).get("mid_sentence_gap")
    if not isinstance(hesitation, (int, float)) or not isinstance(usual, dict):
        return "cant_tell"
    if int(usual.get("n") or 0) < MIN_SAMPLES or not isinstance(usual.get("middle"), (int, float)):
        return "cant_tell"
    earlier = before.get("hesitation_s")
    if (isinstance(earlier, (int, float)) and abs(float(hesitation) - float(earlier)) < 1e-9
            and search.get("fillers_per_100") != before.get("fillers_per_100")):
        return "cant_tell"
    restart = int(search.get("repetitions") or 0) or int(search.get("self_repairs") or 0)
    if float(hesitation) <= float(usual["middle"]) and not restart:
        return "yes"
    return "no"


def _wording_did(measured, normal, words, drafted, old_word, new_word, before) -> str:
    del measured, normal, old_word, new_word, before
    return "yes" if drafted and _contains(words, drafted) else "no"


def _line_present(measured, normal, words, drafted, old_word, new_word, before) -> str:
    del measured, normal, words, drafted, old_word, new_word, before
    return "yes"


_DID = {
    "pause_before_target": _pause_did,
    "split_with_sentence_end": _split_did,
    "new_word_in_old_out": _new_word_did,
    "slower_and_no_filler": _slower_did,
    "hesitation_within_usual": _hesitation_did,
    "simpler_wording": _wording_did,
    "target_line_present": _line_present,
}


def _sentence_end_in(words: list[dict], drafted: str) -> bool:
    if "." not in drafted and "!" not in drafted and "?" not in drafted:
        return False
    index = _find_line(words, drafted)
    if index is None:
        return False
    length = len(_tokens(drafted))
    for word in words[index:index + length]:
        if str(_word_text(word))[-1:] in ".!?…":
            return True
    return False


def hold_outcome(did_it: str, steadier: str, *, line_found: bool) -> dict:
    """The next Take with no help: held, not held, or can't tell."""
    if not line_found or did_it == "cant_tell" or steadier == "cant_tell":
        return {"hold": "cant_tell", "decision": "wait", "credited": False}
    if steadier == "yes":
        return {"hold": "held", "decision": "improved_later", "credited": False}
    return {"hold": "not_held", "decision": "no_credit", "credited": False}


def _line(cause: str, support: str, facts: dict) -> str:
    from services.walk_voice import check as voice_check

    text = _compose(cause, support, facts)
    if voice_check(text) is None:
        return text
    fallback = _FALLBACK.get((cause, support)) or _FALLBACK.get((UNCLEAR, "plain_retry")) or PLAIN_RETRY
    return fallback


def _compose(cause: str, support: str, facts: dict) -> str:
    if support == "plain_retry":
        return PLAIN_RETRY
    if support == "praise":
        return _FALLBACK.get((cause, "praise")) or "You left the gap."
    if support == "coaching":
        return _coaching_line(cause, facts)
    if support == "rephrase":
        return _rephrase_line(cause, facts)
    if support == "easier":
        return easier_word(facts) or "none"
    return _FALLBACK.get((cause, support)) or PLAIN_RETRY


def _coaching_line(cause: str, facts: dict) -> str:
    if cause == "searching":
        helper = str(facts.get("helper") or "").strip()
        if helper and not re.search(r"\d", helper):
            return f"Start with '{helper}'."
        return "Start with 'growth'."
    return _FALLBACK.get((cause, "coaching")) or "Take a breath before this line."


def _rephrase_line(cause: str, facts: dict) -> str:
    line = str(facts.get("target_line") or "").strip()
    if cause == "breath_and_pause":
        return _split(line)
    if cause == "hard_word":
        word = easier_word(facts) or ""
        if word and line:
            return f"{line.rstrip('.')} through {word}."
        return line
    return _shorter(line)


def _split(line: str) -> str:
    words = line.replace(".", "").split()
    if len(words) < 4:
        return line.strip()
    cut = max(2, len(words) // 2)
    return f"{' '.join(words[:cut])}. {' '.join(words[cut:])}."


def _shorter(line: str) -> str:
    words = [word for word in line.replace(".", "").split() if word.casefold() not in {"just", "really", "very"}]
    if len(words) > 6:
        words = words[:6]
    return " ".join(words).strip() + ("." if words else "")


def draft_cards(cause: str, facts: Optional[dict]) -> list[dict]:
    """Every phase-1 card for this cause. Unclear and "can't tell" have none."""
    facts = facts or {}
    if cause not in CAUSES:
        return []
    cards = []
    if cause == "hard_word":
        cards.append({"kind": "easier", "text": easier_word(facts) or "none", "step": 0})
    for index, step in enumerate(steps_for(cause, facts, PHASES_ON)):
        if step["support"] not in ("coaching", "rephrase"):
            continue
        cards.append({
            "kind": step["support"],
            "text": _line(cause, step["support"], facts),
            "step": index,
        })
    cards.append({"kind": "praise", "text": _line(cause, "praise", facts), "step": len(cards)})
    return cards


def guard(payload: Any) -> None:
    """Refuse a speaker payload that carries a measure, a cause, or a decision."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            lowered = str(key).lower()
            if any(hidden in lowered for hidden in SPEAKER_KEYS):
                raise Refusal("AC9_SPEAKER_PAYLOAD", None, 500)
            guard(value)
    elif isinstance(payload, list):
        for item in payload:
            guard(item)


def speaker_line(row: Optional[dict]) -> Optional[str]:
    """The sentence a later screen may show. The decision stays off it."""
    if not isinstance(row, dict):
        return None
    text = str(row.get("text") or "").strip()
    if not text:
        return None
    guard({"line": text})
    return text


def remove_names(text: str) -> str:
    """Drop a capitalised word that is not the start of a sentence."""
    parts = re.split(r"(\s+)", str(text or ""))
    sentence_start = True
    kept = []
    for part in parts:
        if not part or part.isspace():
            kept.append(part)
            continue
        word = part.strip(".,!?;:…\"'")
        if (not sentence_start and word[:1].isupper() and word[1:].islower()
                and word.casefold() not in {"i"}):
            continue
        kept.append(part)
        sentence_start = part[-1:] in ".!?…"
    return "".join(kept)


def example_lines(pairs: list[dict], *, limit: int = 10) -> list[str]:
    """The founder's most recent edits the training export may use, names removed."""
    usable = [row for row in pairs if row.get("releasable") and row.get("surface") in SURFACES.values()]
    lines = []
    for row in usable[:limit]:
        final = remove_names(str(row.get("final_text") or ""))
        if final.strip():
            lines.append(final.strip())
    return lines


def replaces_exercise(database: Any, take_id: str, snippet_id: str) -> bool:
    """A sent support for this moment replaces today's exercise and its hold-back.

    An admin Skip also rules out a fallback exercise. If exclusions cannot
    be verified, withhold this optional exercise.
    """
    if take_id and snippet_id and getattr(database, "client", None) is not None:
        from services.ai_page import skipped_ids

        try:
            if snippet_id in skipped_ids(database, take_id):
                return True
        except Exception:
            logger.warning("review unreadable take=%s", take_id, exc_info=True)
            return True
    try:
        rows = _rows(database, _LADDER_TABLE, take_id=str(take_id))
    except Exception:
        logger.warning("tremble support unreadable take=%s", take_id, exc_info=True)
        return False
    for row in rows:
        if (row.get("kind") == "support" and row.get("sent")
                and str(row.get("moment_id") or "") == str(snippet_id)):
            return True
    return False


def cards(database: Any, take_id: str, moment_id: str, cause: str) -> list[dict]:
    """Will's stored drafts for the admin cards. Empty means the approved samples stay."""
    if cause_of(cause, None) == UNCLEAR and cause not in CAUSES:
        return []
    found = _draft_rows(database, take_id, moment_id, cause)
    easier = next((row for row in found if row.get("kind") == "easier"), None)
    word = str((easier or {}).get("text") or "").strip().casefold()
    hide_rephrase = easier is not None and word in ("", "none")
    ordered = sorted(found, key=lambda row: int(row.get("step") or 0))
    return [{"kind": row["kind"], "text": row["text"]} for row in ordered
            if row.get("kind") in CARD_KINDS and not (hide_rephrase and row.get("kind") == "rephrase")]


def save_card(database: Any, *, founder_id: str, take_id: str, owner_user_id: str,
              moment_id: str, cause: str, kind: str, text: str, commit: bool,
              recording_id: Optional[str] = None) -> dict:
    """Save as they type. One pair when the final differs. Next with no edit keeps none."""
    if kind not in SURFACES:
        raise Refusal("NOT_A_CARD", None, 422)
    found = _draft_rows(database, take_id, moment_id, cause)
    current = next((row for row in found if row.get("kind") == kind), None)
    if current is None:
        return {"saved": True, "edited": False, "kept": False, "cards": [
            {"kind": row["kind"], "text": row["text"]} for row in found
        ]}
    draft = str(current.get("original") or current.get("text") or "")
    changed = _norm(draft) != _norm(text)
    surface = SURFACES[kind]
    if changed:
        _keep_pair(database, founder_id=founder_id, owner_user_id=owner_user_id,
                   take_id=take_id, moment_id=moment_id, cause=cause, kind=kind,
                   surface=surface, draft=draft, final=text.strip(),
                   step=current.get("step"), slide=current.get("slide"),
                   spot=current.get("spot_id"))
        current["text"] = text.strip()
        current["edited"] = True
        _update_draft(database, current)
        if kind == "easier":
            _redraft_after_easier(database, found, text, cause)
    else:
        _drop_pair(database, take_id, moment_id, surface)
        if commit:
            _accept(database, take_id, moment_id, kind, recording_id)
    public = cards(database, take_id, moment_id, cause)
    return {"saved": True, "edited": changed, "kept": changed, "cards": public}


def accepted_counts(database: Any) -> dict[str, int]:
    rows = _all_rows(database, _ACCEPT_TABLE)
    counts = {kind: 0 for kind in CARD_KINDS}
    for row in rows:
        kind = str(row.get("kind") or "")
        if kind in counts:
            counts[kind] += 1
    return counts


def _eligible_spots(database: Any, take_id: str, trembles: list[dict],
                    history: list[dict]) -> tuple[list[dict], list[dict]]:
    """Exclude a skipped source and its follow-ups before replaying the ladder."""
    if getattr(database, "client", None) is None:
        return trembles, history
    from services.ai_page import skipped_pairs

    rows = [r for r in history if r.get("ladder_version") not in (PRACTICE_VERSION, FRAGMENT_VERSION)]
    ids = {str(r["take_id"]) for r in rows if r.get("take_id")}
    skipped = skipped_pairs(database, ids | {take_id})
    if not skipped:
        return trembles, rows
    # Checks on a later Take still carry the original spot ID.
    blocked = {r["spot_id"] for r in rows if r.get("spot_id") and
               (str(r.get("take_id")), str(r.get("moment_id"))) in skipped}
    eligible = []
    for item in trembles:
        if (take_id, str(item.get("moment_id") or item.get("id"))) in skipped:
            blocked.add(_spot_id(item, item.get("facts") or {}))
        else:
            eligible.append(item)
    return eligible, [r for r in rows if r.get("spot_id") not in blocked]


def settle(database: Any, *, user_id: str, take_id: str, recording_id: Optional[str],
           trembles: list[dict], words: Optional[list] = None, pauses: Any = None,
           normal: Optional[dict] = None, reference: Optional[dict] = None,
           try_index: int = 0, history: Optional[list] = None,
           phases: frozenset = PHASES_ON) -> dict:
    """Check an open spot, hold a stopped one, then send at most one support."""
    history = [dict(row) for row in (history if history is not None else _load(database, user_id))]
    trembles, history = _eligible_spots(database, take_id, trembles, history)
    states = replay(history, phases)
    send_next = True
    for spot in list(states.values()):
        if not (spot.get("status") == "open" and spot.get("awaiting")):
            continue
        outcome = _judge(spot, words or [], pauses, normal, reference, try_index)
        row = _event_row(spot, take_id, recording_id, user_id, kind="check",
                         decision=outcome["decision"], did_it=outcome["did_it"],
                         steadier=outcome["steadier"], credited=outcome["credited"],
                         sampled=outcome["sampled"], text=_praise_text(spot) if outcome["decision"] == "praise" else None,
                         payload={"measures": outcome.get("measures") or {}})
        if _insert_row(database, _LADDER_TABLE, row, "take_id,spot_id,kind,step,ladder_version"):
            history.append(row)
            _remember(database, user_id, take_id, row)
        send_next = outcome["decision"] == "next_step"
    states = replay(history, phases)
    for spot in list(states.values()):
        if spot.get("status") != "stopped" or spot.get("held"):
            continue
        if str(spot.get("stopped_take") or "") == str(take_id):
            continue
        outcome = _judge(spot, words or [], pauses, normal, reference, try_index)
        held = hold_outcome(outcome["did_it"], outcome["steadier"], line_found=outcome["line_found"])
        row = _event_row(spot, take_id, recording_id, user_id, kind="hold",
                         decision=held["decision"], did_it=outcome["did_it"],
                         steadier=outcome["steadier"], credited=False, sampled=outcome["sampled"],
                         hold=held["hold"])
        if _insert_row(database, _LADDER_TABLE, row, "take_id,spot_id,kind,step,ladder_version"):
            history.append(row)
            _remember(database, user_id, take_id, row)
    if not send_next:
        return {"action": "wait", "ladder_version": LADDER_VERSION}
    choice = choose(trembles, history, take_id=take_id, phases=phases)
    if choice.get("action") in ("none", "check"):
        return choice
    if choice.get("action") == "left":
        row = _event_row_from_choice(choice, take_id, recording_id, user_id)
        row["decision"] = "left"
        row["kind"] = "check"
        _insert_row(database, _LADDER_TABLE, row, "take_id,spot_id,kind,step,ladder_version")
        _remember(database, user_id, take_id, row)
        return choice
    row = _event_row_from_choice(choice, take_id, recording_id, user_id)
    _insert_row(database, _LADDER_TABLE, row, "take_id,spot_id,kind,step,ladder_version")
    _store_drafts(database, choice, take_id, recording_id)
    _remember(database, user_id, take_id, row)
    _refresh_writer(database, choice, take_id)
    return choice


def keep_capture(database: Any, state: Any, words: list, clips: list, flagged: Any,
                 language: str) -> None:
    """After the cause picker. Never raises, and never calls the writer on this thread."""
    del language
    try:
        trembles = _trembles(clips, flagged, words)
        if not trembles:
            return
        from services.cause_picker_vv import predictions

        take_id = str(getattr(state, "session_id", "") or "")
        # Capture stores guesses separately. Never put them on shared clip
        # objects, which are also used to build the speaker's response.
        guesses = predictions(database, take_id)
        for tremble in trembles:
            if tremble["moment_id"] in guesses:
                tremble["suggestion"] = guesses[tremble["moment_id"]]
        user_id = str(getattr(state, "user_id", "") or "")
        recording_id = None
        session: dict[str, Any] = {}
        getter = getattr(database, "v2_get_session_by_id", None)
        if getter and take_id:
            session = getter(take_id) or {}
            recording_id = session.get("recording_id")
        settle(database, user_id=user_id, take_id=take_id, recording_id=recording_id,
               trembles=trembles, words=_seconds(words))
    except Exception:
        logger.warning("tremble support not kept", exc_info=True)


def _judge(spot: dict, words: list, pauses: Any, normal: Optional[dict],
           reference: Optional[dict], try_index: int) -> dict:
    raw_facts = spot.get("facts")
    facts = raw_facts if isinstance(raw_facts, dict) else {}
    steps = steps_for(str(spot.get("cause") or UNCLEAR), facts, PHASES_ON)
    step = steps[int(spot.get("step") or 0)] if steps and int(spot.get("step") or 0) < len(steps) else {}
    hard_value = facts.get("hard_word")
    hard = hard_value if isinstance(hard_value, dict) else {}
    return check(
        words, target=str(facts.get("target_line") or ""),
        support=str(spot.get("pending_support") or step.get("support") or ""),
        did_it_means=str(spot.get("pending_did_it") or step.get("did_it") or "target_line_present"),
        pauses=pauses, normal=normal, reference=reference, spot_at=spot.get("spot_at"),
        drafted=_line(str(spot.get("cause") or UNCLEAR), str(step.get("support") or ""), facts),
        old_word=str(hard.get("text") or ""), new_word=easier_word(facts) or "",
        try_index=try_index,
    )


def _praise_text(spot: dict) -> str:
    return _line(str(spot.get("cause") or UNCLEAR), "praise", spot.get("facts") or {})


def _trembles(clips: list, flagged: Any, words: list) -> list[dict]:
    flagged_ids = {str(item) for item in (flagged or [])}
    found = []
    for clip in clips or []:
        if str(clip.get("id") or "") not in flagged_ids:
            continue
        piece = (clip.get("metrics") or {}).get("piece") if isinstance(clip.get("metrics"), dict) else {}
        slide = piece.get("slide_index") if isinstance(piece, dict) else None
        start = int(clip.get("start_offset_ms") or 0) / 1000
        duration = int(clip.get("duration_ms") or 0) / 1000
        spoken = _seconds(words)
        inside = [word for word in spoken if start <= float(word.get("start") or 0) < start + duration]
        target = " ".join(_word_text(word) for word in inside).strip()
        lead = [word for word in spoken if float(word.get("end") or 0) <= start]
        facts = {
            "target_line": target,
            "lead_in": " ".join(_word_text(word) for word in lead[-8:]).strip(),
            "first_word": not lead,
            "slide": slide,
            "sentence": clip.get("sentence_index"),
            "cause_passed": True,
        }
        found.append({
            "id": str(clip["id"]), "moment_id": str(clip["id"]),
            "opening": start < 8.0, "strength": float(clip.get("strength") or 1),
            "spot_at": start, "facts": facts, "suggestion": clip.get("suggestion"),
            "label": clip.get("label"),
        })
    return found


def _seconds(words: list) -> list[dict]:
    out = []
    for word in words or []:
        if not isinstance(word, dict):
            continue
        start = word.get("start", word.get("start_ms"))
        end = word.get("end", word.get("end_ms"))
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            continue
        if word.get("start_ms") is not None:
            start, end = float(word["start_ms"]) / 1000, float(word.get("end_ms") or 0) / 1000
        out.append({"word": _word_text(word), "start": float(start), "end": float(end)})
    return out


def _event_row(spot: dict, take_id: str, recording_id: Optional[str], user_id: str, **fields) -> dict:
    return {
        "take_id": take_id, "recording_id": recording_id, "user_id": user_id,
        "spot_id": spot.get("spot_id"), "moment_id": spot.get("moment_id"),
        "slide": spot.get("slide"), "sentence": spot.get("sentence"),
        "cause": spot.get("cause"), "step": int(spot.get("step") or 0),
        "support": spot.get("pending_support"), "spot_at": spot.get("spot_at"),
        "facts": spot.get("facts") or {}, "ladder_version": LADDER_VERSION,
        "writer_version": WRITER_VERSION, "sent": False, "control": False,
        "suitable": False, **fields,
    }


def _event_row_from_choice(choice: dict, take_id: str, recording_id: Optional[str], user_id: str) -> dict:
    return {
        "take_id": take_id, "recording_id": recording_id, "user_id": user_id,
        "spot_id": choice.get("spot_id"), "moment_id": choice.get("moment_id"),
        "slide": choice.get("slide"), "sentence": choice.get("sentence"),
        "cause": choice.get("cause"), "step": int(choice.get("step") or 0),
        "support": choice.get("support"), "kind": choice.get("kind"),
        "did_it_means": choice.get("did_it_means"), "text": choice.get("text"),
        "offer": choice.get("offer"), "after_skip": choice.get("after_skip"),
        "sent": bool(choice.get("sent")), "control": bool(choice.get("control")),
        "suitable": bool(choice.get("suitable")), "decision": choice.get("decision"),
        "spot_at": choice.get("spot_at"), "facts": choice.get("facts") or {},
        "ladder_version": LADDER_VERSION, "writer_version": WRITER_VERSION,
        "credited": False, "sampled": False,
    }


def _store_drafts(database: Any, choice: dict, take_id: str, recording_id: Optional[str]) -> None:
    cause = str(choice.get("cause") or "")
    for card in draft_cards(cause, choice.get("facts") or {}):
        row = {
            "take_id": take_id, "recording_id": recording_id,
            "moment_id": str(choice.get("moment_id") or ""), "cause": cause,
            "kind": card["kind"], "step": card["step"], "text": card["text"],
            "original": card["text"], "writer_version": WRITER_VERSION,
            "slide": choice.get("slide"), "spot_id": choice.get("spot_id"),
            "edited": False, "sent_text": card["text"] if choice.get("sent") and card["kind"] == choice.get("support") else None,
        }
        _insert_row(database, _DRAFT_TABLE, row, "take_id,moment_id,cause,kind,writer_version")


def _refresh_writer(database: Any, choice: dict, take_id: str) -> None:
    """Replace an unsent draft when a key is set. The Take does not wait for it."""
    if not os.environ.get("MISTRAL_API_KEY"):
        return
    try:
        from services.cancellation import start_scoped_thread
    except Exception:
        logger.warning("tremble writer not started", exc_info=True)
        return

    bound = {**choice, "take_id": take_id}

    def run() -> None:
        try:
            for kind in ("coaching", "rephrase", "praise"):
                written = _write_support(database, bound, kind)
                text = written.get(kind)
                if not text:
                    continue
                rows = _draft_rows(database, take_id, str(bound.get("moment_id") or ""), str(bound.get("cause") or ""))
                current = next((row for row in rows if row.get("kind") == kind), None)
                if current and not current.get("edited") and not current.get("sent_text"):
                    current["text"] = text
                    current["original"] = text
                    _update_draft(database, current)
        except Exception:
            logger.warning("tremble writer did not draft take=%s", take_id, exc_info=True)

    try:
        start_scoped_thread(run, name="tremble-writer")
    except Exception:
        logger.warning("tremble writer not started", exc_info=True)


def _write_support(database: Any, choice: dict, support: Optional[str] = None) -> dict[str, str]:
    """The existing writer (N771, N774). A bad answer is dropped."""
    from config import Config
    from services.processing_authorization import ProcessingAuthorizationError
    from services.prompts.walk_voice import SYSTEM
    from services.walk_voice import check as voice_check

    asked = support or str(choice.get("support") or "")
    if asked not in ("coaching", "rephrase", "praise") or not Config.MISTRAL_API_KEY:
        return {}
    raw_facts = choice.get("facts")
    facts = raw_facts if isinstance(raw_facts, dict) else {}
    examples = example_lines(_example_pairs(database, str(choice.get("cause") or ""), asked))
    prompt = _writer_prompt(choice, asked, facts, examples)
    try:
        result = _authorized_line(database, choice, asked, prompt, SYSTEM)
    except ProcessingAuthorizationError:
        return {}
    except Exception:
        logger.warning("tremble writer unavailable", exc_info=True)
        return {}
    text = str(getattr(result, "text", "") or "").strip()
    if not text or voice_check(text) is not None:
        return {}
    return {asked: text}


def _writer_prompt(choice: dict, asked: str, facts: dict, examples: list[str]) -> str:
    recent = "Recent edits:\n" + "\n".join(f"- {line}" for line in examples) if examples else ""
    return (
        "Write the one line for this spot. One or two short sentences. "
        "No numbers. No verdict. Their words may be quoted only as they said them.\n"
        f"Cause: {choice.get('cause')}. Support: {asked}.\n"
        f"Their line: {facts.get('target_line') or ''}\n"
        + recent
    )


def _authorized_line(database: Any, choice: dict, asked: str, prompt: str, system: str):
    """One line inside the Take's provider authority. None when there is no principal."""
    from services.authorized_provider import AuthorizedProviderAdapter, ProviderCoordinates, protected_provider_scope
    from services.llm import chat_complete
    from services.llm_config import REAL_TAKE_INSTRUCTION_SURFACE, SPEC_REAL_TAKE_INSTRUCTION
    from services.processing_authorization import ProcessingAuthorizationService

    take_id = str(choice.get("take_id") or "")
    getter = getattr(database, "v2_get_session_by_id", None)
    loaded = getter(take_id) if getter and take_id else {}
    session = loaded if isinstance(loaded, dict) else {}
    authorization = ProcessingAuthorizationService(database)
    recording = session.get("recording_id")

    def call():
        return chat_complete(
            spec=SPEC_REAL_TAKE_INSTRUCTION, surface=REAL_TAKE_INSTRUCTION_SURFACE,
            system=system, user=prompt,
            user_id=str(session.get("user_id") or "") or None,
            session_id=take_id or None,
            arc_id=str(session.get("arc_id") or "") or None,
        )

    if not authorization.enforced:
        return call()
    principal = authorization.resolve_acquisition_principal(
        str(session.get("owner_principal_id") or ""),
        user_id=str(session.get("user_id") or "") or None,
    )
    if not principal:
        return None
    adapter = AuthorizedProviderAdapter(
        database,
        ProviderCoordinates(principal, take_id or None, str(recording) if recording else None),
        authorization=authorization,
    )
    with protected_provider_scope(adapter, idempotency_prefix=f"tremble-writer:{choice.get('spot_id')}:{asked}"):
        return call()


def _example_pairs(database: Any, cause: str, support: str) -> list[dict]:
    method = getattr(database, "list_tremble_examples", None)
    if method is None:
        return []
    try:
        return list(method(cause, support) or [])
    except Exception:
        logger.warning("tremble examples unreadable", exc_info=True)
        return []


def _remember(database: Any, user_id: str, take_id: str, row: dict) -> None:
    if not user_id:
        return
    line = _memory_line(row)
    if not line or re.search(r"\d", line):
        return
    try:
        from services.speaker_memory import record
        record(database, user_id, "support", {"line": line}, take_session_id=take_id)
    except Exception:
        logger.warning("tremble support not remembered", exc_info=True)


def _memory_line(row: dict) -> str:
    kind = str(row.get("kind") or "")
    support = str(row.get("support") or "")
    decision = str(row.get("decision") or "")
    if kind == "rehearsal":
        return "The first pass at that line was the rehearsal."
    if kind == "skip":
        return "They skipped the support. It is not a failure."
    if decision == "praise":
        return "The line held, and what they did was named."
    if decision == "no_credit":
        return "The line was steadier without the ask."
    if decision == "next_step":
        return "The line was not steadier yet. The next step waits for the next Take."
    if decision == "wait":
        return "The next try will tell."
    if decision == "left":
        return "The spot was left for a coach. The cause was not relabeled."
    if decision == "improved_later":
        return "It settled on a later Take, with no new support."
    words = {
        "coaching": "A short note on how to say the line was kept.",
        "rephrase": "A simpler way to say the line was kept.",
        "praise": "What they did was named.",
        "plain_retry": "Another try at the line was kept.",
    }
    return words.get(support, "A support was kept for one line.")


def _norm(text: str) -> str:
    return " ".join(str(text or "").split()).casefold()


def _draft_rows(database: Any, take_id: str, moment_id: str, cause: str) -> list[dict]:
    rows = _rows(database, _DRAFT_TABLE, take_id=str(take_id), moment_id=str(moment_id))
    return [row for row in rows if str(row.get("cause") or "") == str(cause)
            and str(row.get("writer_version") or "") == WRITER_VERSION]


def _redraft_after_easier(database: Any, found: list[dict], word: str, cause: str) -> None:
    """A new easier word rewrites an unsent rephrase. "none" hides it instead."""
    facts = {"easier_word": word.strip(), "target_line": _target_from(found)}
    for row in found:
        if row.get("kind") != "rephrase" or row.get("sent_text") or row.get("edited"):
            continue
        row["text"] = _line(cause, "rephrase", facts)
        row["original"] = row["text"]
        _update_draft(database, row)


def _target_from(found: list[dict]) -> str:
    for row in found:
        if row.get("target_line"):
            return str(row["target_line"])
    return ""


def _keep_pair(database: Any, *, founder_id: str, owner_user_id: str, take_id: str,
               moment_id: str, cause: str, kind: str, surface: str, draft: str, final: str,
               step: Any, slide: Any, spot: Any) -> None:
    from services.pair_consent import stamp

    existing = _find_pair(database, take_id, moment_id, surface)
    if existing:
        _update_pair_final(database, existing, final)
        return
    consent = stamp(database, surface=surface, owner_user_id=owner_user_id)
    row = {
        "surface": surface, "coach_id": str(founder_id), "owner_user_id": str(owner_user_id),
        "take_session_id": str(take_id), "pattern_key": str(moment_id),
        "draft_text": draft, "final_text": final, "final_kind": "final",
        "draft_model_version": WRITER_VERSION,
        "tremble_stamp": {"cause": cause, "step": step, "slide": slide, "spot": spot,
                          "writer_version": WRITER_VERSION},
        **consent,
    }
    method = getattr(database, "insert_feedback_pair", None)
    if method:
        method(**row)
        return
    client = getattr(database, "client", None)
    if client is not None:
        client.table("feedback_pairs").insert(row).execute()


def _drop_pair(database: Any, take_id: str, moment_id: str, surface: str) -> None:
    existing = _find_pair(database, take_id, moment_id, surface)
    if not existing:
        return
    method = getattr(database, "delete_feedback_pair", None)
    if method:
        method(existing.get("id"))
        return
    client = getattr(database, "client", None)
    if client is not None and existing.get("id"):
        client.table("feedback_pairs").delete().eq("id", existing["id"]).execute()


def _find_pair(database: Any, take_id: str, moment_id: str, surface: str) -> Optional[dict]:
    method = getattr(database, "list_feedback_pairs_for_tremble", None)
    rows = []
    if method:
        rows = list(method(take_id, moment_id, surface) or [])
    else:
        client = getattr(database, "client", None)
        if client is None:
            return None
        rows = list(client.table("feedback_pairs").select("*").eq("take_session_id", str(take_id))
                    .eq("surface", surface).eq("pattern_key", str(moment_id)).execute().data or [])
    return rows[0] if rows else None


def _update_pair_final(database: Any, pair: dict, final: str) -> None:
    method = getattr(database, "update_feedback_pair_final", None)
    if method:
        method(pair.get("id"), final)
        return
    client = getattr(database, "client", None)
    if client is not None and pair.get("id"):
        client.table("feedback_pairs").update({"final_text": final}).eq("id", pair["id"]).execute()


def _accept(database: Any, take_id: str, moment_id: str, kind: str, recording_id: Optional[str]) -> None:
    row = {"take_id": take_id, "recording_id": recording_id, "moment_id": moment_id,
           "kind": kind, "writer_version": WRITER_VERSION}
    _insert_row(database, _ACCEPT_TABLE, row, "take_id,moment_id,kind,writer_version")


def _update_draft(database: Any, row: dict) -> None:
    method = getattr(database, "update_tremble_draft", None)
    if method:
        method(row)
        return
    client = getattr(database, "client", None)
    if client is not None and row.get("id"):
        client.table(_DRAFT_TABLE).update({
            "text": row.get("text"), "edited": bool(row.get("edited")), "original": row.get("original"),
        }).eq("id", row["id"]).execute()


def _load(database: Any, user_id: str) -> list[dict]:
    if not user_id:
        return []
    method = getattr(database, "list_tremble_ladder", None)
    if method:
        try:
            return list(method(user_id) or [])
        except Exception:
            logger.warning("tremble ladder unreadable user=%s", user_id, exc_info=True)
            return []
    return _rows(database, _LADDER_TABLE, user_id=str(user_id))


def _rows(database: Any, table: str, **eq: str) -> list[dict]:
    method = getattr(database, f"list_{table}", None)
    if method:
        return list(method(**eq) or [])
    client = getattr(database, "client", None)
    if client is None:
        return []
    query = client.table(table).select("*")
    for key, value in eq.items():
        query = query.eq(key, value)
    data = query.execute().data or []
    return list(data)


def _all_rows(database: Any, table: str) -> list[dict]:
    method = getattr(database, f"list_all_{table}", None)
    if method:
        return list(method() or [])
    return _rows(database, table)


def _insert_row(database: Any, table: str, row: dict, conflict: str) -> bool:
    method = getattr(database, f"insert_{table}", None)
    if method:
        try:
            return bool(method(dict(row)))
        except Exception:
            logger.warning("tremble row not stored table=%s", table, exc_info=True)
            return False
    client = getattr(database, "client", None)
    if client is None:
        return False
    try:
        result = client.table(table).upsert(
            row, on_conflict=conflict, ignore_duplicates=True,
        ).execute()
    except Exception:
        logger.warning("tremble row not stored table=%s", table, exc_info=True)
        return False
    return bool(getattr(result, "data", None))

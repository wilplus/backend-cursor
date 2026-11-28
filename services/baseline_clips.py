"""Later energy and feeling clips on the same baseline row (N720).

One light question, and only when it fits: the baseline already exists,
this speaker has recorded before, and their message is not itself a
question. Low energy is never asked for. A slower, lower moment is kept
on its own.
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_ASKS = (
    ("energy_high", {
        "en": "When you felt most switched on just now, what was that?",
        "pl": "Kiedy przed chwilą czułeś się najbardziej rozbudzony, co to było?",
    }),
    ("feeling_positive", {
        "en": "What felt good in that?",
        "pl": "Co w tym było przyjemne?",
    }),
    ("feeling_negative", {
        "en": "Was there a moment that felt uncomfortable?",
        "pl": "Czy był moment, który był nieprzyjemny?",
    }),
)


def _open_slot(record: dict) -> str | None:
    """The next clip we may ask for. None while one question is still waiting."""
    for key, _copy in _ASKS:
        slot = record.get(key)
        if slot is None:
            return key
        if isinstance(slot, dict) and slot.get("asked") and "cues" not in slot:
            return None
    return None


def mark_asked(database: Any, user_id: str, key: str) -> None:
    """Remember that this question was asked, so it is not asked again."""
    from services.vv_baseline import load, save

    record = load(database, user_id)
    if not isinstance(record, dict):
        return
    record[key] = {"asked": True}
    save(database, user_id, record)


def question(database: Any, user_id: str, text: str, language: str) -> dict | None:
    """One light question, or None when this turn should be answered normally."""
    from services.chat_mode import is_skip
    from services.vv_baseline import has_earlier_takes, load, ready

    if not user_id or "?" in (text or "") or is_skip(text):
        return None
    record = load(database, user_id)
    if not isinstance(record, dict) or not ready(record) or not has_earlier_takes(database, user_id):
        return None
    key = _open_slot(record)
    if key is None:
        return None
    mark_asked(database, user_id, key)
    copy = dict(_ASKS)[key]
    line = copy.get(language, copy["en"])
    return {
        "answer": line,
        "row_metadata": {"chat_mode": "coach", "baseline_clip": key},
    }


def _below(suite: dict, record: dict, key: str) -> bool:
    heard = suite.get("vocal")
    vocal = heard if isinstance(heard, dict) else {}
    value = vocal.get(key)
    slot = (record.get("cues") or {}).get(key) if isinstance(record.get("cues"), dict) else None
    mean = slot.get("mean") if isinstance(slot, dict) else None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    if not isinstance(mean, (int, float)) or isinstance(mean, bool):
        return False
    return float(value) < float(mean)


def quieter_than_usual(suite: dict, record: dict) -> bool:
    """A natural low-energy moment: slower and lower than this speaker's usual."""
    return _below(suite, record, "speech_rate_wpm") and _below(suite, record, "pitch_mean_st")


def _waiting_key(record: dict) -> str | None:
    for key, _copy in _ASKS:
        slot = record.get(key)
        if isinstance(slot, dict) and slot.get("asked") and "cues" not in slot:
            return key
    return None


def absorb_later(database: Any, user_id: str, audio: bytes, transcript: str,
                  language: str, seconds: float) -> None:
    """Keep a later clip on the baseline row. Low energy is never requested."""
    from services.chat_mode import is_skip
    from services.moment_picker_vv import flat
    from services.vv_baseline import _measure, load, ready, save

    if not user_id or seconds <= 0 or not audio or is_skip(transcript):
        return
    record = load(database, user_id)
    if not isinstance(record, dict) or not ready(record):
        return
    suite = _measure(audio, transcript, language)
    if not isinstance(suite, dict):
        return
    cues = flat(suite)
    if not cues:
        return
    clip = {"cues": cues, "seconds": float(seconds)}
    waiting = _waiting_key(record)
    if waiting:
        record[waiting] = clip
        save(database, user_id, record)
        return
    if record.get("energy_low") is None and quieter_than_usual(suite, record):
        record["energy_low"] = clip
        save(database, user_id, record)

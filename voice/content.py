"""Approved sentences and the Polish pattern list. Drafts never leave here."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from voice.config import CONTENT

logger = logging.getLogger(__name__)


def _read(name: str):
    return json.loads((CONTENT / name).read_text(encoding="utf-8"))


def patterns() -> list[dict]:
    return list(_read("l1/polish.json"))


def active_patterns() -> list[dict]:
    return [row for row in patterns() if row.get("active")]


def sentences() -> list[dict]:
    return list(_read("sentences.json"))


def sentence_by_id(sentence_id: str) -> dict | None:
    for row in sentences():
        if row.get("id") == sentence_id:
            return row
    return None


def approved_sentences() -> list[dict]:
    return [row for row in sentences() if row.get("status") == "approved"]


def stress_map() -> dict[str, int]:
    raw = _read("stress.json")
    return {str(word).lower(): int(index) for word, index in raw.items()}


def coach_audio_path(pattern_id: str) -> Path | None:
    folder = CONTENT / "coach_audio"
    for suffix in (".wav", ".mp3"):
        path = folder / f"{pattern_id}{suffix}"
        if path.is_file():
            return path
    logger.info("coach audio missing for %s", pattern_id)
    return None


def kept_word_stress_targets(sentence: dict) -> list[str]:
    """Drop a word-stress target whose dictionary stress is second-to-last."""
    stress = stress_map()
    kept = []
    for word in sentence.get("targets") or []:
        key = str(word).lower()
        syllables = _syllables(key)
        primary = stress.get(key)
        if syllables >= 3 and primary == syllables - 1:
            logger.warning("dropped %s: primary stress is second-to-last", key)
            continue
        kept.append(key)
    return kept


def _syllables(word: str) -> int:
    vowels = "aeiouy"
    count = 0
    prev = False
    for char in word:
        now = char in vowels
        if now and not prev:
            count += 1
        prev = now
    return max(count, 1)

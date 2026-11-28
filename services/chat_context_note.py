"""The short note every chat reply reads first (N718, step 2).

The presentation topic, or 'none yet'. The listener and the setting, when
they are known. A few words from each earlier bubble. Questions and
examples are built from this, so they do not come out of the blue.
"""
from __future__ import annotations

from typing import Any


def _few_words(text: str, limit: int = 12) -> str:
    """Step 2. The first few words of one bubble."""
    words = (text or "").split()
    return " ".join(words[:limit])


def build(topic: str | None, listener: str | None, setting: str | None,
          bubbles: list[Any]) -> str:
    """Step 2. One note. Every mode reads it before it replies."""
    subject = (topic or "").strip() or "none yet"
    who = (listener or "").strip()
    where = (setting or "").strip()
    heard = []
    for bubble in bubbles[-6:]:
        if isinstance(bubble, dict):
            text = str(bubble.get("content") or bubble.get("body") or "")
        else:
            text = str(bubble or "")
        short = _few_words(text)
        if short:
            heard.append(short)
    lines = [f"Topic: {subject}."]
    if who or where:
        lines.append(f"Listener: {who or 'unknown'}. Setting: {where or 'unknown'}.")
    if heard:
        lines.append("Earlier: " + " | ".join(heard))
    return " ".join(lines)

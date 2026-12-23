"""Fail if the voice chat or its settings use ElevenLabs again.

The founder took it out on 23 Dec 2026: it costs money, and the open model
learns the voice from the person's own readings. The old usage meter, king
templates and full clones stay gone too.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATHS = [
    ROOT / "voice",
    ROOT / "voice_worker.py",
    ROOT / "routes" / "v2" / "voice_chat.py",
    ROOT / "services" / "voice_practice.py",
    ROOT / "scripts" / "run_fixtures.py",
    ROOT / "scripts" / "export_willab.py",
    ROOT / "config.yaml",
    ROOT / "config.py",
    ROOT / ".env.example",
    ROOT / "services" / "secrets.py",
    ROOT / "content" / "consent.json",
    ROOT / "migrations" / "a_voice_chat_keeps_each_students_practice.sql",
]
NEEDLES = (
    "elevenlabs",
    "eleven_usage",
    "eleven_voice",
    "king_templates",
    "clone_full",
    "fallback_king",
)


def _files() -> list[Path]:
    found: list[Path] = []
    for path in PATHS:
        if path.is_file():
            found.append(path)
        elif path.is_dir():
            found.extend(item for item in path.rglob("*") if item.is_file())
    return found


def main() -> int:
    hits = []
    for path in _files():
        if path.suffix in {".pth", ".npy", ".wav", ".pyc"}:
            continue
        text = path.read_text(errors="ignore").lower()
        for needle in NEEDLES:
            if needle in text:
                hits.append(f"{path.relative_to(ROOT)}: {needle}")
    if hits:
        print("voice chat still names the removed provider:")
        print("\n".join(hits))
        return 1
    print("voice chat provider check: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())

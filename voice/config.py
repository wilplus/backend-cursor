"""Voice-loop settings. Every number lives in content/voice.json."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "content"


def load_config(path: Path | None = None) -> dict:
    target = path or (CONTENT / "voice.json")
    return json.loads(target.read_text(encoding="utf-8"))


def variant_settings(config: dict, exaggerated: bool) -> dict:
    return dict(config["exaggerated" if exaggerated else "normal"])

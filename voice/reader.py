"""The reading voice: Kokoro (Apache-2.0) says the sentence the native way.

The open model in voice/tone.py then makes that reading sound like the person.
Never feed the person's own take in here: it would keep their mistakes.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from voice.settings import load

SAMPLE_RATE = 24000
_PIPELINE = None


class ReaderMissing(Exception):
    code = "voice_unavailable"


def pipeline():
    global _PIPELINE
    if _PIPELINE is not None:
        return _PIPELINE
    try:
        from kokoro import KPipeline
    except ImportError as exc:
        raise ReaderMissing("voice_unavailable") from exc
    _PIPELINE = KPipeline(lang_code="a", repo_id=load()["reader"]["repo_id"])
    return _PIPELINE


def voice_for(median_hz: float) -> str:
    """A low voice for a low speaker, so the open model has less to change."""
    cfg = load()["reader"]
    if 0 < median_hz < float(cfg["low_pitch_hz"]):
        return str(cfg["low_voice"])
    return str(cfg["high_voice"])


def read(text: str, voice: str, dest: Path) -> Path:
    parts = [np.asarray(audio, dtype=np.float32) for _, _, audio in pipeline()(text, voice=voice, speed=1.0)]
    if not parts:
        raise ReaderMissing("voice_unavailable")
    dest.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(dest), np.concatenate(parts), SAMPLE_RATE)
    return dest

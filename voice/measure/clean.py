"""ffmpeg cleaning. Analysis audio is 16 kHz. Clone audio stays 44.1 kHz."""

from __future__ import annotations

import subprocess
from pathlib import Path

from voice.settings import load


def to_wav(source: Path, dest: Path, sample_rate: int) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(source),
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-af",
        "loudnorm",
        str(dest),
    ]
    subprocess.run(command, check=True, capture_output=True)
    return dest


def clean_pair(source: Path, folder: Path) -> tuple[Path, Path]:
    cfg = load()["audio"]
    analysis = to_wav(source, folder / "analysis.wav", int(cfg["analysis_hz"]))
    clone = to_wav(source, folder / "clone.wav", int(cfg["clone_hz"]))
    return analysis, clone

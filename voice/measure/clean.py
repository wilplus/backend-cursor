"""ffmpeg clean: 16 kHz mono, denoise, loudness normalise."""
from __future__ import annotations

import subprocess
from pathlib import Path


def clean_wav(source: Path, dest: Path, sample_rate: int = 16000) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg", "-y", "-i", str(source),
        "-ac", "1", "-ar", str(sample_rate),
        "-af", "afftdn,loudnorm",
        str(dest),
    ]
    ran = subprocess.run(command, capture_output=True, text=True, check=False)
    if ran.returncode != 0 or not dest.is_file():
        raise RuntimeError(ran.stderr[-400:] or "ffmpeg failed")
    return dest

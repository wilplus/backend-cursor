"""ffmpeg cleaning. Analysis audio is 16 kHz. Clone audio stays 44.1 kHz."""

from __future__ import annotations

import subprocess
import tempfile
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


def wav_bytes(audio: bytes) -> bytes:
    if audio[:4] == b"RIFF":
        return audio
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source = root / "take"
        source.write_bytes(audio)
        return to_wav(source, root / "take.wav", 44100).read_bytes()


def reference_wav(parts: list[Path], folder: Path) -> Path:
    wavs = [to_wav(part, folder / f"part-{index}.wav", 44100) for index, part in enumerate(parts)]
    listing = folder / "parts.txt"
    listing.write_text("".join(f"file '{path}'\n" for path in wavs))
    dest = folder / "reference.wav"
    command = [
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
        "-t", "110", "-ac", "1", "-ar", "44100", str(dest),
    ]
    subprocess.run(command, check=True, capture_output=True)
    return dest


def clean_pair(source: Path, folder: Path) -> tuple[Path, Path]:
    cfg = load()["audio"]
    analysis = to_wav(source, folder / "analysis.wav", int(cfg["analysis_hz"]))
    clone = to_wav(source, folder / "clone.wav", int(cfg["clone_hz"]))
    return analysis, clone

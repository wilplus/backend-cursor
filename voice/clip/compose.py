"""Join tip, before word, after word twice, and the fixed sentence."""

from __future__ import annotations

import subprocess
from pathlib import Path

from voice.settings import load


def _silence(path: Path, ms: int) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono",
            "-t",
            f"{ms / 1000:.3f}",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


def assemble(parts: dict[str, Path], dest: Path) -> dict:
    pauses = load()["clip"]
    order = [
        ("tip", parts["tip"], pauses["tip_pause_ms"]),
        ("you", parts["before"], pauses["word_pause_ms"]),
        ("you_fixed", parts["after"], pauses["repeat_pause_ms"]),
        ("you_fixed_again", parts["after"], pauses["sentence_pause_ms"]),
        ("sentence", parts["sentence"], 0),
    ]
    folder = dest.parent
    lines = []
    cursor = 0
    segments = []
    for name, audio, pause in order:
        lines.append(f"file '{audio}'")
        duration = _duration_ms(audio)
        segments.append({"id": name, "start_ms": cursor, "end_ms": cursor + duration})
        cursor += duration
        if pause:
            silence = folder / f"{name}-pause.wav"
            _silence(silence, int(pause))
            lines.append(f"file '{silence}'")
            cursor += int(pause)
    listing = folder / "concat.txt"
    listing.write_text("\n".join(lines))
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
            "-af",
            "loudnorm",
            str(dest),
        ],
        check=True,
        capture_output=True,
    )
    return {"path": str(dest), "segments": segments, "duration_ms": cursor}


def _duration_ms(path: Path) -> int:
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return int(float(probe.stdout.strip()) * 1000)

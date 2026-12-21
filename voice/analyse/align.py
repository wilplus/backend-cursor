"""Forced alignment against the known sentence.

Montreal Forced Aligner is used when `mfa` is on the path. Without it the
recording is alignment_failed, and no pattern is chosen.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def align_sentence(wav: Path, sentence: str, work: Path) -> dict:
    binary = shutil.which("mfa")
    if not binary:
        logger.info("Montreal Forced Aligner is not installed")
        return {"ok": False, "reason": "alignment_failed", "words": []}
    work.mkdir(parents=True, exist_ok=True)
    corpus = work / "corpus"
    corpus.mkdir(exist_ok=True)
    shutil.copy(wav, corpus / "take.wav")
    (corpus / "take.lab").write_text(sentence, encoding="utf-8")
    out = work / "aligned"
    command = [
        binary, "align", str(corpus), "english_us_arpa",
        "english_us_arpa", str(out), "--clean",
    ]
    ran = subprocess.run(command, capture_output=True, text=True, check=False)
    textgrid = out / "take.TextGrid"
    if ran.returncode != 0 or not textgrid.is_file():
        logger.info("alignment failed: %s", (ran.stderr or "")[-200:])
        return {"ok": False, "reason": "alignment_failed", "words": []}
    return {"ok": True, "reason": None, "words": _words_from_grid(textgrid)}


def _words_from_grid(path: Path) -> list[dict]:
    words = []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for index, line in enumerate(lines):
        if "text =" not in line:
            continue
        text = line.split("=", 1)[1].strip().strip('"')
        if not text or text in {"sil", "sp", "spn"}:
            continue
        start = _nearby_number(lines, index, "xmin")
        end = _nearby_number(lines, index, "xmax")
        if start is None or end is None:
            continue
        words.append({"word": text.lower(), "start": start, "end": end})
    return words


def _nearby_number(lines: list[str], index: int, key: str) -> float | None:
    for line in lines[max(0, index - 3):index]:
        if key in line:
            try:
                return float(line.split("=", 1)[1].strip())
            except ValueError:
                return None
    return None

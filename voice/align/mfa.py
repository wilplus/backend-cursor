"""Align a known sentence. Missing MFA is an alignment failure, not a guess."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


class AlignmentFailed(Exception):
    code = "alignment_failed"


def align(wav: Path, text: str, out_dir: Path) -> dict:
    if not shutil.which("mfa"):
        raise AlignmentFailed("alignment_failed")
    out_dir.mkdir(parents=True, exist_ok=True)
    corpus = out_dir / "corpus"
    corpus.mkdir(exist_ok=True)
    (corpus / "take.wav").write_bytes(wav.read_bytes())
    (corpus / "take.lab").write_text(text)
    command = [
        "mfa",
        "align",
        str(corpus),
        "english_us_arpa",
        "english_us_arpa",
        str(out_dir / "aligned"),
        "--clean",
    ]
    try:
        subprocess.run(command, check=True, capture_output=True)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        detail = getattr(exc, "stderr", b"") or b""
        logger.error("mfa align failed: %s", detail[-2000:])
        raise AlignmentFailed("alignment_failed") from exc
    textgrid = out_dir / "aligned" / "take.TextGrid"
    if not textgrid.exists():
        raise AlignmentFailed("alignment_failed")
    return {"textgrid": str(textgrid), "text": text}

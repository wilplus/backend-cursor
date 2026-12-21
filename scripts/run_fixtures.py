"""Run the voice pipeline offline on test recordings.

Usage:
  python scripts/run_fixtures.py --audio take.wav --sentence-id ws_01 --user-voice voice.npy --out outdir
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from voice.align.mfa import AlignmentFailed, align
from voice.clip.compose import assemble
from voice.measure.clean import clean_pair
from voice.measure.signal import measure_wav
from voice.tone import convert, embedding


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", required=True)
    parser.add_argument("--sentence-id", required=True)
    parser.add_argument("--user-voice", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    analysis, clone = clean_pair(Path(args.audio), out)
    voice = Path(args.user_voice)
    if voice.suffix != ".npy":
        embedding(voice, out / "voice.npy")
        voice = out / "voice.npy"
    started = time.time()
    before = convert(clone, voice, out / "before.wav")
    before_s = time.time() - started
    started = time.time()
    after = convert(clone, voice, out / "after.wav")
    after_s = time.time() - started
    tip = out / "tip.wav"
    if not tip.exists():
        tip.write_bytes(before.read_bytes())
    clip = assemble(
        {"tip": tip, "before": before, "after": after, "sentence": after},
        out / "clip.mp3",
    )
    report = {
        "sentence_id": args.sentence_id,
        "measure": measure_wav(str(analysis)),
        "before_s": round(before_s, 2),
        "after_s": round(after_s, 2),
        "clip": clip,
    }
    try:
        report["alignment"] = align(analysis, args.sentence_id, out / "align")
    except AlignmentFailed:
        report["alignment"] = {"error": "alignment_failed"}
    (out / "analysis.json").write_text(json.dumps(report))
    print(json.dumps({"before_s": report["before_s"], "after_s": report["after_s"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Run the voice pipeline offline on test recordings.

Usage: python scripts/run_fixtures.py --audio take.wav --sentence-id ws_01 --out outdir
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from voice.align.mfa import AlignmentFailed, align
from voice.measure.clean import clean_pair
from voice.measure.signal import measure_wav


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", required=True)
    parser.add_argument("--sentence-id", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    analysis, _clone = clean_pair(Path(args.audio), out)
    report = {"sentence_id": args.sentence_id, "measure": measure_wav(str(analysis))}
    try:
        report["alignment"] = align(analysis, args.sentence_id, out / "align")
    except AlignmentFailed:
        report["alignment"] = {"error": "alignment_failed"}
    (out / "analysis.json").write_text(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

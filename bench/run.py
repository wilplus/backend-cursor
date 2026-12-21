"""python -m bench.run --audio in.wav --sentence-id ws_01 --variant contrast --out outdir/"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from voice.analyse.run import run_analysis
from voice.clip.compose import build_clip
from voice.config import load_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", required=True)
    parser.add_argument("--sentence-id", required=True)
    parser.add_argument("--variant", default="contrast")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    analysis = run_analysis(Path(args.audio), args.sentence_id, out_dir)
    analysis["variant"] = args.variant
    (out_dir / "analysis.json").write_text(json.dumps(analysis, indent=2), encoding="utf-8")
    cleaned = out_dir / "steps" / "clean.wav"
    if cleaned.is_file():
        words = analysis.get("words") or []
        build_clip(
            cleaned,
            out_dir,
            analysis.get("chosen"),
            words,
            load_config(),
            exaggerated=args.variant == "exaggerated",
        )
    else:
        _empty_steps(out_dir)
    _listening_sheet(out_dir)
    return 0


def _empty_steps(out_dir: Path) -> None:
    steps = out_dir / "steps"
    steps.mkdir(parents=True, exist_ok=True)


def _listening_sheet(out_dir: Path) -> None:
    # A CSV is not a new doc. The columns are the listening review.
    sheet = out_dir / "listening_sheet.csv"
    sheet.write_text(
        "clip,sounds_like_the_student_1_to_5,natural_1_to_5,glitch_yes_or_no\n"
        f"{out_dir / 'clip.wav'},,,\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    raise SystemExit(main())

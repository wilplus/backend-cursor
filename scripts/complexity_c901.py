#!/usr/bin/env python3
"""Ruff C901 at 10. A function over 10 must already be in
scripts/complexity_c901_baseline.json, and a listed one may only come down.

    python scripts/complexity_c901.py            # check
    python scripts/complexity_c901.py --update   # re-freeze, shrink only

The older radon gate (scripts/complexity_ratchet.py) still freezes anything
over 25. This one is the tighter list.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "scripts" / "complexity_c901_baseline.json"
THRESHOLD = 10
_COMPLEX = re.compile(r"`([^`]+)` is too complex \((\d+) > (\d+)\)")


def ruff_offenders() -> dict[str, int]:
    tool = shutil.which("ruff") or sys.executable
    cmd = [tool] if tool != sys.executable else [sys.executable, "-m", "ruff"]
    proc = subprocess.run(
        [*cmd, "check", ".", "--select", "C901", "--output-format", "json"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    if proc.returncode not in (0, 1):
        raise SystemExit(f"ruff failed ({proc.returncode}): {proc.stderr}")
    out: dict[str, int] = {}
    for item in json.loads(proc.stdout or "[]"):
        match = _COMPLEX.search(item.get("message") or "")
        if not match:
            continue
        name, score, _limit = match.group(1), int(match.group(2)), int(match.group(3))
        path = Path(item["filename"])
        try:
            path = path.relative_to(ROOT)
        except ValueError:
            pass
        key = f"{path}:{name}"
        out[key] = max(out.get(key, 0), score)
    return out


def check(current: dict[str, int], baseline: dict[str, int]) -> list[str]:
    problems = []
    for key, score in sorted(current.items()):
        frozen = baseline.get(key)
        if frozen is None:
            problems.append(f"{key}: complexity {score} > {THRESHOLD} and not in the baseline. Split it.")
        elif score > frozen:
            problems.append(f"{key}: complexity {score} is above its frozen {frozen}. It may only come down.")
    for key, frozen in sorted(baseline.items()):
        score = current.get(key)
        if score is None:
            problems.append(f"{key}: no longer over {THRESHOLD}. Remove it from the baseline.")
        elif score < frozen:
            problems.append(f"{key}: complexity {score} is below its frozen {frozen}. Lower the baseline.")
    return problems


def main(argv: list[str]) -> int:
    current = ruff_offenders()
    if "--update" in argv:
        BASELINE.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"froze {len(current)} functions over {THRESHOLD}")
        return 0
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    problems = check(current, baseline)
    if problems:
        print(f"complexity: {len(problems)} problem(s):")
        for line in problems:
            print("  " + line)
        return 1
    print(f"complexity: clean. {len(current)} functions over {THRESHOLD}, all frozen.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

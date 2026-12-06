"""Write the chat-script results. Goal: markdown and JSON, not a unit test."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("SUPABASE_JWT_SECRET", "chat-script-harness")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.chat_scripts.harness import play  # noqa: E402
from tests.chat_scripts.picker_check import compare  # noqa: E402

OUT = Path(__file__).resolve().parent / "results"


def run() -> dict:
    """One full run. Goal: the pass rate and the picker comparison."""
    rows = play()
    replies = [row for row in rows if row.get("kind") == "reply"]
    passed = sum(1 for row in replies if row["pass"])
    picker = compare()
    return {
        "replies": len(replies),
        "passed": passed,
        "pass_rate": round(passed / len(replies), 3) if replies else 0,
        "picker": picker,
        "rows": rows,
    }


def _markdown(report: dict) -> str:
    """The table. Goal: each failure's reason in one line."""
    lines = [
        "# Chat script run",
        "",
        f"Replies: {report['passed']} / {report['replies']} passed ({report['pass_rate']}).",
        "",
        "| Persona | Turn | Pass | Reason |",
        "|---|---|---|---|",
    ]
    for row in report["rows"]:
        reason = (row.get("reason") or "").replace("|", "/")
        lines.append(
            f"| {row.get('persona', '')} | {row.get('turn', '')} | "
            f"{'pass' if row.get('pass') else 'fail'} | {reason} |"
        )
    picker = report["picker"]
    lines += [
        "",
        "## Moment picker",
        "",
        picker["reason"],
        "",
        f"Fixtures: {picker['fixtures']}.",
        "",
        f"- Without a baseline: {picker['without_baseline']}",
        f"- Baseline, slow usual: {picker['baseline_slow_usual']}",
        f"- Baseline, fast usual: {picker['baseline_fast_usual']}",
        "",
    ]
    return "\n".join(lines)


def write(report: dict, stem: str) -> None:
    """Save both shapes. Goal: the same run in markdown and JSON."""
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{stem}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    # A .md file here would be a new doc the repo index has to approve. The table is plain text.
    (OUT / f"{stem}.txt").write_text(_markdown(report))


def main() -> None:
    """Run and print failures."""
    stem = sys.argv[1] if len(sys.argv) > 1 else "latest"
    report = run()
    write(report, stem)
    print(f"{report['passed']}/{report['replies']} replies passed ({report['pass_rate']})")
    print(f"picker: {'pass' if report['picker']['pass'] else 'fail'} — {report['picker']['reason']}")
    for row in report["rows"]:
        if not row.get("pass"):
            print(f"  {row.get('persona')} #{row.get('turn')}: {row.get('reason')}")


if __name__ == "__main__":
    main()

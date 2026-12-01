"""Export an existing synthetic golden run for private version comparison."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable

from tests.evals import harness

SURFACE = "speaking_coach"


def report_for(version: str, cases: list[harness.GoldenCase],
               verdicts: list[harness.Verdict], dataset: bytes) -> dict:
    languages = {case.id: case.input.get("eval_language") for case in cases}
    if set(languages.values()) != {"en", "pl"} or len(verdicts) != len(cases) or (
        {verdict.case_id for verdict in verdicts} != set(languages)
    ):
        raise ValueError("Both languages and a verdict for every case are required")
    return {
        "version": version,
        "suite": "coach_replies",
        "cohort": "golden",
        "dataset": hashlib.sha256(dataset).hexdigest(),
        "cases": [
            {"id": verdict.case_id, "language": languages[verdict.case_id],
             "description": verdict.description, "outcome": _outcome(verdict),
             "output": _output(verdict)}
            for verdict in verdicts
        ],
    }


def _outcome(verdict: harness.Verdict) -> str:
    if verdict.passed:
        return "pass"
    if verdict.output is None:
        return "unscored"
    return "fail"


def _output(verdict: harness.Verdict) -> str:
    if verdict.output is None:
        return ""
    if isinstance(verdict.output, str):
        return verdict.output[:6000]
    return json.dumps(verdict.output, ensure_ascii=False)[:6000]


def run_and_export(path: Path, version: str, adapter: Callable[[dict], Any]) -> int:
    if not harness.has_api_key():
        print("No provider key configured. No comparison report was written.")
        return 2
    dataset = (harness.GOLDEN_DIR / f"{SURFACE}.jsonl").read_bytes()
    cases = harness.load_golden(SURFACE)
    start = time.perf_counter()
    verdicts = harness.run_surface(SURFACE, adapter)
    harness.print_report(verdicts, time.perf_counter() - start)
    report = report_for(version, cases, verdicts, dataset)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 1 if any(harness.is_blocking_failure(verdict) for verdict in verdicts) else 0

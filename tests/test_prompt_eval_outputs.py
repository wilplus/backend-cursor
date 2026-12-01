"""
GUARD      The live grader sees the same wording and playback actions the
           speaker receives with the chat answer.
CATCHES    Losing the conditional sentence inside a wording card, or treating
           a false, missing or string playback flag as a displayed player.
IF REMOVED Correct artifact replies can fail the evals, or unavailable audio
           can be described to the grader as available.
PROVES     test_wording_conditions_remain_visible_to_the_grader
           test_only_a_strict_true_playback_flag_describes_a_player
WHY        Founder requested an eval audit after repeated generic coaching,
           2026-11-24; N694 keeps the exercise with its current source.
"""
import pytest

from tests.evals.harness import _semantic_output
from tests.evals import harness
from tests.evals.workbench_report import report_for


def test_wording_conditions_remain_visible_to_the_grader():
    words = "Who could lead the pilot if it's approved?"
    view = _semantic_output({"answer": "Try this question.", "wording": {"words": words}})
    assert words in view.split("Full structured response:", 1)[0]
    assert "Try this question." in view


@pytest.mark.parametrize("flag", [True, False, None, "true"])
def test_only_a_strict_true_playback_flag_describes_a_player(flag):
    view = _semantic_output({"answer": "Listen to this line.", "voice_source": "clip", "playback": flag})
    assert ("Displayed audio player:" in view) is (flag is True)


def test_workbench_report_preserves_the_dataset_language_and_missing_verdicts():
    cases = harness.load_golden("speaking_coach")
    data = (harness.GOLDEN_DIR / "speaking_coach.jsonl").read_bytes()
    verdicts = [harness.Verdict(case.id, case.surface, False) for case in cases]
    with pytest.raises(ValueError):
        report_for("candidate", cases, verdicts[:-1], data)

    report = report_for("candidate", cases, verdicts, data)
    assert report["cohort"] == "golden"
    assert {row["language"] for row in report["cases"]} == {"en", "pl"}
    assert all(row["outcome"] == "unscored" for row in report["cases"])

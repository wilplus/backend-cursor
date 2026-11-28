"""
STORY    As a new speaker, I want a baseline of my own voice from a short
         neutral chat, so that later takes are compared with me.
OUTCOME
  O1  Sixty seconds of speech with a few cues is ready. Less is not.
  O2  Each new answer updates the mean, and a skip is not speech.
  O3  A moment is read against that baseline. Without one, the take's own
      middle is used, and a library pair is not rewritten.
  O4  Small talk is the mode until a baseline and a recording both exist.
      Asking whether it is working switches to evaluative.
PROVES   O1 -> test_sixty_seconds_with_cues_is_ready
         O2 -> test_a_second_answer_moves_the_mean
         O3 -> test_a_moment_is_read_against_the_stored_baseline
         O4 -> test_the_mode_follows_the_event
WHY      N718. The warm-up is the speaker's own voice, not a score.
"""
from services.chat_mode import is_skip, resolve
from services.moment_picker_vv import deviations
from services.vv_baseline import blank, fold, normalise, ready
from services.warmup_chat import one_question


def _suite(rate):
    return {"vocal": {"speech_rate_wpm": rate, "pitch_mean_st": 10, "loudness_sd_db": 4},
            "verbal": {"fillers_per_100": 1}}


def test_sixty_seconds_with_cues_is_ready():
    record = fold(blank(), _suite(120), 30)
    assert ready(record) is False
    record = fold(record, _suite(140), 30)
    assert ready(record) is True


def test_a_second_answer_moves_the_mean():
    record = fold(fold(blank(), _suite(100), 10), _suite(200), 10)
    assert record["cues"]["speech_rate_wpm"]["n"] == 2
    assert record["cues"]["speech_rate_wpm"]["mean"] == 150
    assert is_skip("Pomiń") is True


def test_a_moment_is_read_against_the_stored_baseline():
    record = fold(fold(blank(), _suite(100), 40), _suite(100), 30)
    moved = normalise(_suite(150), record)
    assert moved["speech_rate_wpm"] > 0
    suites = {str(i): _suite(100 + i) for i in range(3)}
    assert deviations(suites) == {}
    assert deviations(suites, record)


def test_the_mode_follows_the_event():
    assert resolve(has_baseline=False, session_has_recording=False,
                   appraisal=False, question="hello", has_earlier_takes=False) == "small_talk"
    assert resolve(has_baseline=False, session_has_recording=False,
                   appraisal=False, question="hello", has_earlier_takes=True) == "coach"
    assert resolve(has_baseline=True, session_has_recording=True,
                   appraisal=False, question="hello") == "coach"
    assert resolve(has_baseline=True, session_has_recording=True,
                   appraisal=True, question="hello") == "appraisal"
    assert resolve(has_baseline=True, session_has_recording=True,
                   appraisal=False, question="Is it working?") == "evaluative"
    assert one_question("One two three? And another?") == "One two three?"

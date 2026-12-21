"""
STORY    A signed-in student records in the voice chat and the job is stored.
OUTCOME
  O1  A recording is refused without a sign-in.
  O2  Only an approved sentence is offered.
  O3  The clip segments have names and no score.
"""

from voice.content import approved_sentences
from voice.detect.pick import pick_one, word_stress


def test_a_recording_without_a_sign_in_is_refused(app_client):
    response = app_client.post("/v2/voice/recordings")
    assert response.status_code == 401


def test_only_approved_sentences_are_offered():
    rows = approved_sentences()
    assert rows
    assert all(row["status"] == "approved" and not row.get("probe") for row in rows)
    assert rows[0]["id"] == "ws_01"


def test_an_unclear_stress_margin_is_not_an_error():
    syllables = [
        {"prominence": 1.0},
        {"prominence": 0.9},
        {"prominence": 0.2},
    ]
    assert word_stress(syllables, expected_index=0) is None


def test_the_picker_returns_one_pattern():
    picked = pick_one(
        [
            {"pattern": "word_stress", "confidence": 0.8},
            {"pattern": "final_fall", "confidence": 0.2},
        ],
        {"word_stress": 0.9, "final_fall": 0.6},
    )
    assert picked["pattern"] == "word_stress"

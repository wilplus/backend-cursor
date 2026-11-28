"""
STORY: An acted recording is transcribed in one call, in the language the
    founder chose, so the words come back without a second pass.
OUTCOME: The import marks one transcription call in the language the
    founder chose.
PROVES: test_an_import_is_one_call_in_the_chosen_language.
"""
from services.training_import import stamp_spoken_language


def test_an_import_is_one_call_in_the_chosen_language():
    context = {}
    stamp_spoken_language(context, " EN ")
    assert context == {
        "language": "en",
        "transcription_language": "en",
        "one_transcription": True,
    }

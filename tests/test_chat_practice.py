"""STORY As a speaker correcting a recorded passage, I want the Sniper in
         the reply and the mic to check my retry, then let me move on.
OUTCOME O1 The published passage opens the Sniper with its exact words.
        O2 A comparable improved retry closes the target without another correction.
        O3 An off-cue or unmeasurable retry offers one optional same-target attempt.
PROVES O1, O2, O3 -> test_retry_advances_only_after_the_same_passage_lands
WHY N741 keeps progress grounded in the retry and stops unnecessary corrections.
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services import chat_practice

ARC = "44915a4a-202f-4da6-ae58-bfd4cd3af906"
TAKE = "8f981025-b5fc-4301-9152-21018ba5d7ac"
SNIPPET = "b2f4611c-4dcc-4d8f-83b1-d62d450ac5c8"
REPLY = "82eb645b-ad8c-489d-a7af-b987ae206b67"
TURN = "6f8111cc-d382-4a61-bf27-67ba06c5ce28"
MESSAGE = "8798cfa3-c057-42a7-a1cf-97bcf01da342"
WORDS = "Otóż nie, nie znam."


def _say_at(rate):
    period = 60 / rate
    return [{"word": word, "start": index * period + 1.5, "end": (index + 1) * period + 1.5}
            for index, word in enumerate(WORDS.split())]


@pytest.mark.parametrize(("retry_wpm", "outcome"), [(141, "improved"), (166, "improved"), (210, "same"), (79, "same")])
def test_retry_advances_only_after_the_same_passage_lands(monkeypatch, retry_wpm, outcome):
    original = {"id": SNIPPET, "transcript": WORDS, "words": _say_at(219)}
    database = SimpleNamespace(
        get_ideal_text_document_core=lambda *_: {"id": "snapshot", "source_take_session_id": TAKE},
        read_ideal_text_feedback_bake=lambda *_: {"changes": [{"one_fix": "tempo"}]},
        get_snippets_by_session=lambda *_: [original],
    )
    monkeypatch.setattr("services.ideal_text_feedback_bake._bake_enabled", lambda: True)
    monkeypatch.setattr("services.tempo_stretch.pick_for_take", lambda *_: {"index": 0, "reading": "rushed"})
    text, metadata = chat_practice.published_pace(database, "user", ARC, TAKE, "pl")
    assert "utrzymać piłeczkę na środku paska" in text
    assert metadata["chat_practice"] == {"tool": "sniper", "words": WORDS, "reading": "rushed",
                                          "original_wpm": pytest.approx(219)}
    original["words"] = _say_at(140)  # A later reanalysis cannot change the offered pace baseline.
    monkeypatch.setattr(chat_practice.Config, "SUPABASE_JWT_SECRET", "unit-test-secret")
    metadata["arc_id"] = ARC
    chat_practice.sign_bot_metadata("user", REPLY, metadata)
    offer_row = {"client_id": REPLY, "role": "bot", "kind": "text", "metadata": metadata}
    database.get_lounge_message_by_client_id = lambda user, key: {
        **offer_row,
    } if (user, key) == ("user", REPLY) else None
    monkeypatch.setattr("services.lounge_clips.owned_chat_moment", Mock(return_value=({"arc_id": ARC}, original)))
    heard = {"transcript": WORDS, "metrics": {"wpm": 157}, "verbal_cues": {"words": _say_at(retry_wpm)},
             chat_practice.REPLY_ID: REPLY}
    source = {"id": MESSAGE, "client_id": TURN, "metadata": {
        "arc_id": ARC, "take_session_id": TAKE, "review_focus": {"step": "practise", "snippet_id": SNIPPET},
    }}
    monkeypatch.setattr("services.lounge_voice_reply.read_attempt", Mock(return_value=(source, heard)))
    result, next_meta = chat_practice.retry_reply(database, "user", TURN, ARC, "pl")
    resolution = next_meta[chat_practice.RESOLUTION]
    assert (resolution["reply_id"], resolution["outcome"], resolution["keep_offer"]) == (REPLY, outcome, False)
    if outcome == "improved":
        assert "tempo" in result.lower()
        assert chat_practice.META not in next_meta
        assert next_meta[chat_practice.COMPLETED]["snippet_id"] == SNIPPET
        assert resolution["retry_message_id"] == MESSAGE
        assert next_meta["coach_moment"]["snippet_id"] == SNIPPET
    else:
        assert "piłeczkę" in result
        assert next_meta[chat_practice.META]["words"] == WORDS
        assert next_meta[chat_practice.META]["attempts"] == 1
    saved = {"client_id": TURN, "role": "bot", "kind": "text", "metadata": next_meta}
    chat_practice.sign_bot_metadata("user", TURN, next_meta)
    if outcome == "improved":
        assert chat_practice.repeat_offer([offer_row, saved], "user", "pl") is None
    assert chat_practice.retry_reply(database, "someone-else", TURN, ARC, "pl") is None
    assert chat_practice.repeat_offer([offer_row], "user", "pl")[1]["chat_practice"]["words"] == WORDS
    with monkeypatch.context() as change:
        change.setattr(database, "client", object(), raising=False)
        change.setattr("services.ai_page.skipped_ids", lambda *_: {SNIPPET})
        assert chat_practice.published_pace(database, "user", ARC, TAKE, "pl") is None
        assert chat_practice.repeat_offer([offer_row], "user", "pl", database) is None
        assert chat_practice.blocked_reply(database, "user", REPLY)
        assert chat_practice.retry_reply(database, "user", TURN, ARC, "pl") is None
    metadata["chat_practice"]["words"] = "An altered offer"
    assert chat_practice.repeat_offer([offer_row], "user", "pl") is None
    assert chat_practice.retry_reply(database, "user", TURN, ARC, "pl") is None


@pytest.mark.parametrize(("language", "appraisal", "before_words", "line", "report"), [
    ("en", False, "There are various options on the table.", "I recommend approving the pilot.", ""),
    ("pl", True, "Obawiam się pytania o koszty.", "Mam konkretne dane i mogę na nich oprzeć odpowiedź.", "Teraz jest łatwiej."),
])
def test_linked_mic_retry_keeps_wording_and_reported_appraisal_separate(
    monkeypatch, language, appraisal, before_words, line, report,
):
    monkeypatch.setattr(chat_practice.Config, "SUPABASE_JWT_SECRET", "unit-test-secret")
    chat = {"chat_id": "selected", "place": "speaking"}
    original = {"client_id": MESSAGE, "metadata": chat}
    retry = {"client_id": TURN, "metadata": {**chat, chat_practice.REPLY_ID: REPLY}}
    offer = {**chat, **chat_practice.clip_exercise(MESSAGE, line, appraisal=appraisal)}
    chat_practice.sign_bot_metadata("user", REPLY, offer)
    bot = {"client_id": REPLY, "role": "bot", "kind": "text", "metadata": offer}
    database = SimpleNamespace(get_lounge_message_by_client_id=lambda _user, key: {TURN: retry, REPLY: bot}.get(key))
    audio = {MESSAGE: (original, {"transcript": before_words}),
             TURN: (retry, {"transcript": line, chat_practice.REPLY_ID: REPLY})}
    monkeypatch.setattr("services.lounge_voice_reply.read_attempt", lambda _db, _user, key, _projects: audio.get(key))

    answer, metadata = chat_practice.recorded_retry(database, "user", TURN, None, line)
    assert metadata["chat_voice_focus"]["turn_id"] == TURN
    assert chat_practice.META not in metadata
    if appraisal:
        assert "opanowania" in answer
        assert chat_practice.COMPLETED not in metadata
        chat_practice.sign_bot_metadata("user", SNIPPET, metadata)
        saved = {"client_id": SNIPPET, "role": "bot", "kind": "text", "metadata": metadata}
        _, transition = chat_practice.appraisal_reply(report, [saved], "user", language)
        assert transition["chat_practice_appraisal"]["speaker_report"] == report
        assert chat_practice.COMPLETED not in transition
    else:
        assert "move on" in answer
        assert metadata[chat_practice.COMPLETED]["source_turn"] == MESSAGE

"""
STORY    As a speaker, I want Will to remember my speaking work across
         projects without turning private rows or machine labels into a
         verdict, so that the conversation feels longitudinal and honest.
OUTCOME
  O1  Ordinary chat, jokes and short follow-ups use deterministic routing and
      never pay for a separate intent-classifier call.
  O2  Sparse and rich histories both produce a bounded, source-labelled
      context packet, with calibrated sparse-data instructions.
  O3  Only the speaker's own visible Takes, current Ideal Text and shared
      coach words reach the prompt; project chat, foreign rows and private
      settings do not.
  O4  English and Polish target the immediate typed message language.
O5  A source change, explicit invalidation or TTL expiry refreshes the derived
     packet; cache hits and logical DB reads are observable within a budget.
  O6  Scores, rankings, verdicts, digits and other forbidden output fail
      closed to the existing chat path.
  O7  An older named talk keeps its exact Take, saved audience and goal.
  O8  Similar talks require a clear choice, and comparable passages stay on the same slide.
  O9  When feedback is missing, the coach uses available passages and one relevant reviewed exercise.
  O10 Saved vocal observations reach the coach with the exact spoken passage from the selected Take.
  O11 A comparison uses the two requested recent Takes and gives its example in the reply text.
  O12 An assessment of delivery asks for a clip when only words are available.
PROVES   O11 -> test_last_two_recordings_get_one_sayable_line_in_speaking_coach_text
         O12 -> test_delivery_question_with_only_a_transcript_asks_for_audio
         O1 -> test_routes_without_an_llm_classifier
         O2 -> test_sparse_and_rich_contexts_are_explicit
         O3 -> test_rich_context_is_owner_scoped_and_has_no_project_chat
         O4 -> test_content_language_is_preserved_for_english_and_polish
         O5 -> test_cache_refreshes_and_respects_the_read_budget
         O6 -> test_forbidden_generated_output_falls_back
         O7 -> test_named_older_talk_uses_exact_take_and_hybrid_retrieval
         O8 -> test_similar_talks_are_disambiguated_before_retrieval, test_comparison_grounds_the_same_slide_without_feedback
         O9 -> test_missing_feedback_uses_one_relevant_library_exercise
         O10 -> test_selected_take_supplies_passage_and_delivery_without_shared_feedback
WHY      Speaking Coach redesign and activation, 2026-11-18.
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services import speaking_coach

USER = "speaker-1"


def _take(take_id, arc_id, created_at, text, *, user_id=USER, index=1):
    return {
        "id": take_id,
        "user_id": user_id,
        "owner_principal_id": f"principal-{user_id}",
        "recording_id": f"recording-{take_id}",
        "arc_id": arc_id,
        "take_index": index,
        "created_at": created_at,
        "analysis_state": "ready",
        "recording_kind": "spoken",
        "paired_session_id": None,
        "intake_context": {"topic": f"topic-{arc_id}", "audience": "team"},
        "slide_transcripts": [{"index": 0, "transcript": text}],
    }


class FakeTakes:
    def __init__(self, index_rows, sessions):
        self.index_rows = index_rows
        self.sessions = sessions
        self.calls = {"index": 0, "many": 0, "slides": 0}

    def list_user_arc_sessions(self, user_id, **_kwargs):
        self.calls["index"] += 1
        return [row for row in self.index_rows if row.get("user_id", user_id) == user_id]

    def get_arc_sessions_many(self, arc_ids):
        self.calls["many"] += 1
        return {
            arc: [
                {key: value for key, value in row.items()
                 if key != "slide_transcripts"}
                for row in self.sessions.get(arc, [])
            ]
            for arc in arc_ids
        }

    def get_slide_transcripts_many(self, session_ids):
        self.calls["slides"] += 1
        return {
            str(row["id"]): {
                "id": row["id"],
                "user_id": row.get("user_id"),
                "slide_transcripts": row.get("slide_transcripts"),
            }
            for rows in self.sessions.values()
            for row in rows
            if str(row.get("id")) in {str(value) for value in session_ids}
        }


class FakeDB:
    def __init__(self, *, rich=True):
        arc_a = "project-a"
        arc_b = "project-b"
        self.client = None
        self.profile = {"domain": "product", "goal": "speak clearly"} if rich else {}
        self.takes = FakeTakes(
            [
                {"id": "a1", "user_id": USER, "arc_id": arc_a,
                 "take_index": 1, "created_at": "2026-01-01", "status": "completed"},
                {"id": "a2", "user_id": USER, "arc_id": arc_a,
                 "take_index": 2, "created_at": "2026-02-01", "status": "completed"},
                {"id": "b1", "user_id": USER, "arc_id": arc_b,
                 "take_index": 1, "created_at": "2026-03-01", "status": "completed"},
            ] if rich else [],
            {
                arc_a: [
                    _take("a1", arc_a, "2026-01-01", "The opening was hesitant and long.", index=1),
                    _take("a2", arc_a, "2026-02-01", "The opening is shorter and clearer.", index=2),
                    _take("foreign", arc_a, "2026-03-01", "FOREIGN PRIVATE TRANSCRIPT", user_id="other", index=3),
                ],
                arc_b: [
                    _take("b1", arc_b, "2026-03-01", "I explain the customer problem plainly.", index=1),
                ],
            },
        )
        self.ideal = {
            arc_a: {"source_take_session_id": "a2", "payload": {"text": "A concise opening about the customer problem."}},
            arc_b: {"source_take_session_id": "b1", "payload": {"text": "A practical story for the team."}},
        }
        self.lounge_was_read = False

    def get_user_profile(self, user_id):
        assert user_id == USER
        return dict(self.profile)

    def get_ideal_text_document_core(self, arc_id, user_id):
        assert user_id == USER
        return self.ideal.get(arc_id)

    def list_sent_coach_take_words(self, take_ids, *, limit):
        assert limit > 0
        return [{"take_session_id": take_ids[0], "text": "Lead with the customer problem.",
                 "shared_at": "2026-02-02"}] if take_ids else []

    def list_shared_moment_answers(self, user_id, take_ids, *, limit):
        assert user_id == USER and limit > 0
        return [{"owner_user_id": USER, "take_session_id": take_ids[0],
                 "answer_text": "The clear opening gave the audience a place to enter.",
                 "shared_at": "2026-02-03"}] if take_ids else []

    def get_lounge_messages_page(self, *_args, **_kwargs):
        self.lounge_was_read = True
        raise AssertionError("Speaking Coach must not read project chat history")


def _config(**overrides):
    values = {
        "SPEAKING_COACH_ENABLED": True,
        "SPEAKING_COACH_CONTEXT_CACHE_TTL_SECONDS": 60,
        "SPEAKING_COACH_MAX_DB_READS": 16,
        "SPEAKING_COACH_MAX_PROJECTS": 4,
        "SPEAKING_COACH_MAX_EVIDENCE": 12,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _result(answer, evidence=(), **extra):
    return SimpleNamespace(
        text=json.dumps({"answer": answer, "evidence": list(evidence), **extra}), parsed=None,
        model="gpt-4o-mini", duration_ms=12,
    )


def test_routes_without_an_llm_classifier():
    from services.llm_config import SPEC_SPEAKING_COACH

    assert speaking_coach.classify_turn("tell me a joke") == "general"
    assert speaking_coach.classify_turn("powiedz mi żart") == "general"
    assert speaking_coach.classify_turn("what changed between my takes?") == "longitudinal"
    assert speaking_coach.classify_turn("what changed in my recording?") == "longitudinal"
    assert speaking_coach.classify_turn("jak mogę nagrać nowy Take?") == "product_faq"
    assert speaking_coach.classify_turn(
        "and this?", [{"role": "assistant", "content": "What matters most?"}]
    ) == "follow_up"
    assert speaking_coach.classify_turn("what is Willab?") == "product_faq"

    database = FakeDB(rich=False)
    calls = []

    def generate(**kwargs):
        calls.append(kwargs)
        return _result("That sounds like a useful place to start.")

    with patch("services.llm.chat_complete", generate), \
            patch("services.master_doc_rag._classify_intent",
                  side_effect=AssertionError("classifier must not run")):
        answer = speaking_coach.answer(
            database, USER, "what should I practise?", history=[],
            app_config=_config(),
        )
    assert answer is not None
    assert len(calls) == 1
    assert calls[0]["surface"] == "speaking_coach"
    assert calls[0]["spec"] is SPEC_SPEAKING_COACH


def test_chat_librarian_uses_the_coach_before_private_legacy_context():
    from services import chat_query

    database = FakeDB(rich=False)
    payload = {"answer": "A grounded answer.", "show_record_ui": False,
               "suggested_action": None}
    debug = {"route": "longitudinal", "model_calls": 1}
    with patch("services.speaking_coach.answer", return_value=(payload, debug)), \
            patch("services.master_doc_rag.answer_question",
                  side_effect=AssertionError("legacy path must not run")), \
            patch.object(database, "get_user_settings",
                         side_effect=AssertionError("private notes must not run"),
                         create=True):
        # The database double is intentionally minimal: a Coach answer
        # must settle before the legacy context readers are even imported.
        response, intent = chat_query._librarian(
            database, USER, "what changed?", [], _config(), None,
        )
    assert intent == "speaking_coach"
    assert response["answer"] == "A grounded answer."


@pytest.mark.parametrize(("question", "expectation", "old_advice_request"), [
    ("How do I sound to you?", "record a short clip", "General advice"),
    ("jak mówię, twoim zdaniem?", "Nagraj krótką próbkę", "Ogólna wskazówka"),
    ("How did I sound in my speech?", "record a short clip", "Could you give me some general speaking tips?"),
])
def test_a_typed_delivery_question_without_a_recording_only_invites_a_clip(question, expectation, old_advice_request):
    from services import chat_query

    speaking_coach.clear_cache()
    database = FakeDB(rich=False)
    history = [{"role": "assistant", "content": "Hi! How can I help?"}]
    with patch("services.llm.chat_complete", side_effect=AssertionError("no delivery generation without a recording")):
        offer, intent = chat_query._librarian(database, USER, question, history, _config())
        redirected, _ = chat_query._librarian(database, USER, old_advice_request, history, _config())
    assert intent == "speaking_coach"
    assert expectation in offer["answer"]
    assert offer["suggested_actions"] == ["record_short_clip"]
    assert offer["debug"]["model_calls"] == 0
    assert redirected["suggested_actions"] == ["record_short_clip"]
    assert redirected["debug"]["model_calls"] == 0


@pytest.mark.parametrize(("ask", "accepted", "heard"), [
    ("How do I sound?", "Yes, please.", "I haven’t heard you speak in this chat"),
    ("Jak mówię, twoim zdaniem?", "Tak, proszę.", "Nie słyszałem jeszcze"),
])
def test_selected_chat_stays_silent_until_the_speaker_chooses_audio(ask, accepted, heard):
    from services import chat_query

    database = FakeDB()
    rows = []

    def turn(text):
        return chat_query.answer_chat(
            database, user_id=USER, question=text, history=[], context=None,
            app_config=_config(), finalize=lambda reply, _intent: reply, own_chat_id="fresh-chat",
        )

    with patch("services.chat_practice.speaking_rows", return_value=rows), \
            patch("services.own_chats.read_chats", return_value=[]), \
            patch("services.speaker_insights.answer", side_effect=AssertionError("global insights")), \
            patch("services.llm.chat_complete", side_effect=AssertionError("generated audio assessment")):
        first = turn(ask)
        assert heard in first["answer"]
        rows.append({"role": "bot", "kind": "text", "body": first["answer"], "metadata": first})
        ready = turn(accepted)
    assert first["suggested_actions"] == ["record_short_clip"]
    assert ready["row_metadata"] == {"chat_recording_ready": True}
    assert database.takes.calls["many"] == 0


@pytest.mark.parametrize(("messages", "language", "instruction"), [
    (("I want to practice my speaking skills", "ok, where do I click to record?"), "en", "Tap the mic to record."),
    (("Chcę poćwiczyć mówienie.", "Dobra, gdzie mam kliknąć, żeby nagrać?"), "pl",
     "Naciśnij mikrofon, żeby zacząć nagrywać."),
])
def test_recording_requests_ready_the_take_mic_in_the_current_chat(monkeypatch, messages, language, instruction):
    from services import chat_practice, chat_query, speaking_setup

    monkeypatch.setattr(chat_practice.Config, "SUPABASE_JWT_SECRET", "setup-test-signer")
    rows = []
    chat_id = "current-chat"
    database = SimpleNamespace(get_speaking_setup_rows=lambda *_: rows, get_lounge_messages_page=lambda *_, limit: rows)
    monkeypatch.setattr("services.own_chats.rows_in_chat", lambda _db, user, selected, stored:
                        stored if (user, selected) == (USER, chat_id) else [])
    monkeypatch.setattr("services.chat_query._librarian", lambda *_args, **_kwargs: pytest.fail("Recording is a chat capability"))

    def save(reply, _intent):
        _, written = chat_query._chat_turn_rows(database, USER, "", reply["answer"], row_metadata=reply["row_metadata"],
                                               scope_metadata={"chat_id": chat_id})
        rows.insert(0, written[-1])
        return reply

    for text in messages:
        reply = chat_query.answer_chat(
            database, user_id=USER, question=text, history=[], context=None, own_chat_id=chat_id,
            app_config=SimpleNamespace(SPEAKING_COACH_ENABLED=False), finalize=save,
        )
        assert reply["answer"] == instruction
        assert reply["row_metadata"]["chat_recording_ready"] == "take"
        assert reply["row_metadata"]["speaking_setup_chat"] == chat_id
    assert speaking_setup.load(database, USER, chat_id) == {
        "language": language, "open_deadline": False, "rehearsal_offer": False, "step": "practice",
    }


@pytest.mark.parametrize(("setup", "context", "last_reply"), [
    ({"step": "audience", "topic": "Friday decision"}, None, {}),
    ({}, {"review_focus": {"step": "practise", "snippet_id": "selected-fragment"}}, {}),
    ({}, None, {"suggested_actions": ["record_short_clip"]}),
])
def test_recording_directions_keep_setup_answers_and_fragment_retries_on_the_short_mic(monkeypatch, setup, context, last_reply):
    from services import chat_query

    database = SimpleNamespace(get_lounge_messages_page=lambda *_, limit:
                               [{"role": "bot", "kind": "text", "metadata": last_reply}])
    monkeypatch.setattr("services.speaking_setup.load", lambda *_: setup)
    monkeypatch.setattr("services.own_chats.rows_in_chat", lambda _db, _user, _chat_id, rows: rows)
    reply = chat_query.answer_chat(
        database, user_id=USER, question="Where do I click to record?", history=[], context=context,
        own_chat_id="current-chat", app_config=_config(), finalize=lambda payload, _intent: payload,
    )
    assert reply["answer"] == "Tap the mic to record."
    assert reply["row_metadata"] == {"chat_recording_ready": True}



@pytest.mark.parametrize(("start", "topic", "audience", "goal", "steps", "skip"), [
    ("I need to prepare for a presentation", "A product launch", "Customers", "Try the beta",
     ("What are you", "Who are you speaking to", "What do you", "When will"), "Continue to Practice"),
    ("Muszę przygotować się do prezentacji", "Premiera produktu", "Klienci", "Zapis na testy",
     ("O czym", "Komu", "Co chcesz", "Kiedy"), "Przejdź do ćwiczeń"),
])
def test_talk_setup_persists_in_the_selected_chat_and_can_be_reopened(
    monkeypatch, start, topic, audience, goal, steps, skip,
):
    from services import chat_practice, chat_query, speaking_setup

    monkeypatch.setattr(chat_practice.Config, "SUPABASE_JWT_SECRET", "setup-test-signer")
    database = FakeDB(rich=False)
    history = []

    def save(reply, _intent):
        _, messages = chat_query._chat_turn_rows(
            database, USER, "", reply["answer"], row_metadata=reply["row_metadata"],
            scope_metadata={"chat_id": active_chat},
        )
        history.insert(0, messages[-1])
        return reply

    monkeypatch.setattr(database, "get_speaking_setup_rows", lambda *_: history, raising=False)
    monkeypatch.setattr(database, "get_lounge_messages_page", lambda *_, **_options: history)

    def send(text):
        return chat_query.answer_chat(
            database, user_id=USER, question=text, history=[], context=None, app_config=_config(),
            finalize=save, own_chat_id=active_chat,
        )

    active_chat = "my-talk"
    with patch("services.llm.chat_complete", side_effect=AssertionError("setup uses no model")), \
            patch("services.own_chats.read_chats", return_value=[]):
        for text, expected in zip((start, topic, audience, goal), steps):
            assert expected in send(text)["answer"]
        assert speaking_setup.load(database, USER, "other-talk") == {}
        assert speaking_setup.load(database, "other-speaker", active_chat) == {}
        assert speaking_setup.load(database, USER, active_chat)["audience"] == audience
        assert send(skip)["row_metadata"]["coaching_mode"] == "coaching"
        edit = "Zmień termin wystąpienia" if "Muszę" in start else "Change speaking date"
        edit_reply = send(edit)
        assert "pick_talk_deadline" in edit_reply["suggested_actions"]
        assert edit_reply["row_metadata"]["coaching_mode"] == "coaching"
        assert send("2098-12-01")["row_metadata"]["speaking_setup"]["deadline"] == {"day": "2098-12-01"}
    assert speaking_setup.load(database, USER, active_chat)["goal"] == goal


def test_talk_setup_keeps_a_voice_introduction_and_calendar15_requires_an_exact_instant():
    from datetime import datetime, timedelta, timezone

    from services import speaking_setup
    from services.chat_voice_reference import Reference

    now = datetime(2026, 12, 2, 11, 45, tzinfo=timezone.utc)
    assert speaking_setup.parse_deadline("2026-03-29 02:15 Europe/Warsaw",
                                         datetime(2026, 3, 1, tzinfo=timezone.utc)) is None
    assert speaking_setup.parse_deadline("2026-10-25 02:15 Europe/Warsaw",
                                         datetime(2026, 10, 1, tzinfo=timezone.utc)) is None
    deadline = speaking_setup.parse_deadline("2026-12-02 13:00 Europe/Warsaw", now)
    assert speaking_setup.mode({"step": "audience"}, now) == "introduction"
    assert speaking_setup.mode({}, now, has_take=True) == "coaching"
    for coaching in ({"step": "practice"}, {"introduction": True, "coaching_started": True, "step": "practice"}):
        assert speaking_setup.mode({**coaching, "deadline": deadline}, now) == "calendar15"
        assert speaking_setup.mode({**coaching, "deadline": deadline}, now - timedelta(seconds=1)) == "coaching"
        assert speaking_setup.mode({**coaching, "deadline": deadline}, now + timedelta(minutes=15)) == "coaching"
        assert speaking_setup.mode({**coaching, "deadline": {"day": "2026-12-02"}}, now) == "coaching"

    evidence = {"transcript": "Chcę opowiedzieć o nowym projekcie.", "language": "pl"}
    context = {"speaking_setup_intro": True}
    with patch("services.chat_voice_reference.resolve", return_value=Reference("clip", "", "turn", evidence)):
        assert speaking_setup.spoken_intro(None, USER, "turn", "edited caption", context, "chat", {}, []) is None
    with patch("services.chat_voice_reference.resolve",
               return_value=Reference("clip", "", "turn", evidence, current_recording=True)):
        intro = speaking_setup.spoken_intro(None, USER, "turn", "edited caption", context, "chat", {}, [])
    assert intro["answer"] == "Komu chcesz o tym opowiedzieć?"
    assert intro["row_metadata"]["speaking_setup"]["topic"] == evidence["transcript"]


@pytest.mark.parametrize(("introduction", "question"), [
    ("I’ll be on stage. I’m talking about booking tools for libraries.",
     "Who will be in the audience?"),
    ("Będę mówić na scenie, chcę opowiedzieć o dłuższych godzinach otwarcia biblioteki.",
     "Kto będzie na widowni?"),
    ("Mój projekt dotyczy oszczędzania energii. Poprowadzę konsultację dla pracowników.",
     "Z kim będziesz na konsultacji?"),
    ("My consultation is one on one. I’ll talk about returning to work.",
     "Who will you be speaking with?"),
    ("Mam prezentację online o budżecie.", "Ile osób mniej więcej dołączy na żywo?"),
    ("I’m giving an online presentation about pricing. About twenty people will join.",
     "How many do you expect to have their cameras on?"),
    ("My talk is on Zoom. Five colleagues will join with their cameras off. I’ll talk about booking tools.",
     "Who’s joining online?"),
    ("I’ll talk about training people to present online.",
     "Who are you speaking to about this?"),
    ("I'm presenting online about a survey of 20 people.",
     "Roughly how many people will join live?"),
])
def test_setup_asks_one_audience_question_from_the_introduction(introduction, question):
    from services import speaking_setup

    reply = speaking_setup.respond(introduction, [], "chat", {"step": "topic", "language": "pl"}, "pl")
    assert reply["answer"] == question
    assert reply["suggested_actions"] == []
    setup = reply["row_metadata"]["speaking_setup"]
    assert setup["step"] == "audience"
    assert setup["topic"] == introduction


@pytest.mark.parametrize("edited_caption", [False, True])
def test_personal_chat_uses_the_recorded_project_intro_for_its_audience_question(monkeypatch, edited_caption):
    from services import chat_query
    from services.chat_voice_reference import Reference

    words = ("I'm going to talk about it briefly. The project is focused on helping sales representatives "
             "actually manage their nerves and be well prepared for the representation of their company.")
    evidence = {"transcript": words, "language": "en"}
    database = SimpleNamespace(get_lounge_messages_page=lambda *_args, **_kwargs: [])
    monkeypatch.setattr("services.own_chats.read_chats", lambda *_args: [{"id": "chat"}])
    monkeypatch.setattr("services.speaking_intro_answers.propose_context", lambda *_args: {})
    monkeypatch.setattr("services.chat_voice_reference.resolve", lambda *_args, **_kwargs:
                        Reference("clip", "", "turn", evidence, current_recording=True))
    monkeypatch.setattr("services.chat_query._librarian", lambda *_args, **_kwargs: pytest.fail("Setup owns this turn"))
    reply = chat_query.answer_chat(
        database, user_id=USER, question="I’m giving a presentation on Zoom." if edited_caption else words, history=[],
        context={"speaking_setup_intro": True}, own_chat_id="chat", user_client_id="turn", app_config=_config(),
        finalize=lambda payload, _intent: payload,
    )
    assert reply["answer"] == "Who are you speaking to about this?"
    assert reply.get("suggested_actions", []) == []
    assert reply["row_metadata"]["speaking_setup"]["topic"] == words


def test_spoken_setup_answers_and_each_step_have_one_way_forward():
    from services import speaking_setup
    from services.chat_voice_reference import Reference

    chat = "qa-talk"
    saved = {"step": "audience", "topic": "We need a decision by Friday.", "language": "pl"}
    spoken = {"transcript": "Zespół projektowy.", "language": "pl"}
    with patch("services.chat_voice_reference.resolve",
               return_value=Reference("clip", "", "turn", spoken, current_recording=True)):
        answer = speaking_setup.spoken_intro(None, USER, "turn", "edited caption", {}, chat, saved, [])
        assert speaking_setup.spoken_intro(None, USER, "turn", "edited caption",
                                          {"clip_reference": "selected"}, chat, saved, []) is None
    assert answer["row_metadata"]["speaking_setup"]["audience"] == "Zespół projektowy."
    assert answer["suggested_actions"] == []
    goal = answer["row_metadata"]["speaking_setup"]
    deadline = speaking_setup.respond("Decyzję w sprawie budżetu.", [], chat, goal, "pl")
    assert deadline["suggested_actions"] == ["pick_talk_deadline"]
    setup = deadline["row_metadata"]["speaking_setup"]
    for value in ("Ustaw termin później", "2098-12-01"):
        ready = speaking_setup.respond(value, [], chat, setup, "pl")
        if value == "2098-12-01":
            assert ready["suggested_actions"] == ["calendar15_rehearsal"]
            ready = speaking_setup.respond("Pomiń rozgrzewkę", [], chat, ready["row_metadata"]["speaking_setup"], "pl")
        assert ready["suggested_actions"] == ["continue_to_practice"]
        practice = speaking_setup.respond("Przejdź do ćwiczeń", [], chat, ready["row_metadata"]["speaking_setup"], "pl")
        assert practice["suggested_actions"] == ["start_first_recording"]
        assert practice["row_metadata"]["chat_recording_ready"] == "take"


@pytest.mark.parametrize("deck", [None, ["Slide title that is different from the speaker's topic"]])
def test_new_chat_intro_carries_its_checklist_into_coaching(monkeypatch, deck):
    from services import chat_practice, chat_query, speaking_setup
    from services.chat_voice_reference import Reference

    chat_id = "new-chat"
    rows = []
    database = SimpleNamespace(get_speaking_setup_rows=lambda *_args: rows,
                               get_lounge_messages_page=lambda *_args, **_kwargs: rows)
    monkeypatch.setattr(chat_practice.Config, "SUPABASE_JWT_SECRET", "introduction-test-signer")
    monkeypatch.setattr("services.own_chats.read_chats", lambda *_args: [{"id": chat_id}])
    monkeypatch.setattr("services.chat_query._librarian", lambda *_args, **_kwargs: pytest.fail("Introduction routes the turn"))
    monkeypatch.setattr("services.speaking_intro_answers.propose_context", lambda *_args: {})

    def save(payload, _intent):
        _, written = chat_query._chat_turn_rows(database, USER, "", payload["answer"], row_metadata=payload["row_metadata"],
                                               scope_metadata={"chat_id": chat_id})
        rows.insert(0, written[-1])
        return payload

    def send(text, *, turn=None, **context):
        reply = chat_query.answer_chat(database, user_id=USER, question=text, history=[], context=context,
                                      own_chat_id=chat_id, user_client_id=turn, app_config=_config(), finalize=save)
        return reply, speaking_setup.load(database, USER, chat_id)

    reply, state = send("Continue to Coaching", introduction_start=True)
    assert state["step"] == "topic" and reply["suggested_actions"] == []
    assert reply["row_metadata"]["coaching_mode"] == "introduction"
    if deck:
        reply, state = send("Hi", speaking_setup_slides=deck)
        assert reply["answer"] == "What do you want to focus on when you present these slides?"
        assert "topic" not in state
    topic = "I'll speak on stage about keeping the library open later."
    if deck:
        voice = Reference("clip", "", "turn", {"transcript": topic, "language": "en"}, current_recording=True)
        monkeypatch.setattr("services.chat_voice_reference.resolve", lambda *_args, **_kwargs: voice)
        reply, state = send("A different caption", turn="turn", introduction_voice=True, speaking_setup_slides=deck)
    else:
        reply, state = send(topic)
    assert state["step"] == "audience" and state["topic"] == topic and state["setting"] == "stage"
    assert state.get("slides") == deck and reply["answer"] == "Who will be in the audience?"
    assert bool(state.get("introduced_with_slides")) == bool(deck)
    for text, step in [("The library board", "goal"), ("Approve the late opening", "format"),
                       ("Presentation", "duration"), ("Can I use a PDF for my slides?", "duration"),
                       ("Five to seven minutes", "feeling"), ("Nervous about the questions", "deadline"),
                       ("Set the date later", "readiness")]:
        reply, state = send(text)
        assert state["step"] == step
    before_question = reply["answer"]
    assert "Getting there" in reply["row_metadata"]["speaking_choices"]
    reply, state = send("Getting there")
    assert state["step"] == "practice" and state["coaching_started"] and state["readiness_before"] == "partly"
    assert state["duration"] == {"min_seconds": 300, "max_seconds": 420}
    assert reply["answer"].startswith("Introduction complete.")
    assert state["deadline_deferred"] and reply["suggested_actions"] == ["start_first_recording"]
    assert reply["row_metadata"]["introduction_completed"]
    assert speaking_setup.load(database, USER, "other-chat") == {}
    # Reopening the last signed row from an older app enters the same Coaching state.
    old_setup = {**state, "step": "ready"}
    del old_setup["coaching_started"]
    save({"answer": "Introduction complete.", "row_metadata": {
        "speaking_setup": old_setup, "speaking_setup_chat": chat_id,
    }}, "speaking_coach")
    assert speaking_setup.load(database, USER, chat_id) == state
    assert reply["row_metadata"]["coaching_mode"] == "coaching"
    assert reply["row_metadata"]["chat_recording_ready"] == "take"
    assert speaking_setup.coaching_context(state)["feeling"] == "Nervous about the questions"
    assert speaking_setup.coaching_context(state)["format"] == "Presentation"
    assert "readiness_before" not in speaking_setup.coaching_context(state)
    reply, state = send("Finish practice")
    assert reply["answer"] == before_question and state["step"] == "readiness_after"
    reply, state = send("Nearly ready")
    assert state["step"] == "practice" and state["readiness_change"] == "more_ready"
    assert "more ready than when we started" in reply["answer"]
    assert "chat_recording_ready" not in reply["row_metadata"]


@pytest.mark.parametrize("language, opening, audience, goal, question", [
    ("en", "I'll speak to the library board about weekend hours. I want them to approve a Sunday pilot.",
     "the library board", "approve a Sunday pilot", "Where will you be speaking?"),
    ("pl", "Będę mówić do rady biblioteki o godzinach otwarcia. Chcę, żeby zatwierdzili próbne otwarcie w niedzielę.",
     "rady biblioteki", "zatwierdzili próbne otwarcie w niedzielę", "W jakiej sytuacji będziesz mówić?"),
])
def test_introduction_reuses_the_audience_and_goal_already_in_the_opening(language, opening, audience, goal, question):
    from services import speaking_setup

    reply = speaking_setup.introduction_reply(
        opening, "chat", speaking_setup.initial_introduction(language), language,
    )
    state = reply["row_metadata"]["speaking_setup"]
    assert state["audience"] == audience
    assert state["goal"] == goal
    assert state["step"] == "setting"
    assert reply["answer"] == question


@pytest.mark.parametrize("model_available", [True, False])
def test_spoken_introduction_distinguishes_solo_practice_from_a_possible_later_video(monkeypatch, model_available):
    from services import chat_query, speaking_setup
    from services.chat_voice_reference import Reference

    chat_id = "practice-alone"
    background = "I needed a place to write, with enough room for a notebook and a lamp. " * 16
    spoken = ("I’ll talk about why I chose this desk. " + background + "I’ll be talking to myself in my room. "
              "It’s more like a reflective exercise. I just want to sound fluent and confident in English. "
              "I might use it for a TikTok video later. I can rely on the notes I made yesterday.")
    evidence = {"transcript": spoken, "language": "en"}
    database = SimpleNamespace(get_lounge_messages_page=lambda *_args, **_kwargs: [])
    monkeypatch.setattr("services.own_chats.read_chats", lambda *_args: [{"id": chat_id}])
    monkeypatch.setattr("services.chat_voice_reference.resolve", lambda *_args, **_kwargs:
                        Reference("clip", "", "turn", evidence, current_recording=True))

    def read_context(**kwargs):
        assert json.loads(kwargs["user"])["message"] == spoken
        if model_available:
            return SimpleNamespace(parsed={"intent": "answer", "recall": "", "topic_label": "Choosing a writing desk", "facts": [
                {"field": "audience", "quote": "a TikTok video"},
                {"field": "feeling", "quote": "I just want to sound fluent and confident in English"},
                {"field": "topic", "quote": "why I chose this desk"},
            ]})

    monkeypatch.setattr("services.llm.chat_complete", read_context)

    reply = chat_query.answer_chat(
        database, user_id=USER, question="The team will hear it on Zoom.", history=[],
        context={"speaking_setup_intro": True}, own_chat_id=chat_id, user_client_id="turn", app_config=_config(),
        finalize=lambda payload, _intent: payload,
    )
    state = reply["row_metadata"]["speaking_setup"]
    assert state["audience"] == "myself" and state["setting"] == "solo"
    assert state["goal"] == "sound fluent and confident in English"
    assert state["format"] == "reflective exercise"
    assert len(state["topic_label"].split()) <= 4
    if model_available:
        assert state["topic_label"] == "Choosing a writing desk"
        assert state["topic"] == "why I chose this desk"
    assert "feeling" not in state
    assert reply["answer"] == "How long do you want this practice recording to be?"

    reply = speaking_setup.introduction_reply("I feel a bit nervous about hearing my voice.", chat_id, state, "en")
    state = reply["row_metadata"]["speaking_setup"]
    assert state["step"] == "duration" and state["feeling"] == "a bit nervous about hearing my voice"
    reply = speaking_setup.introduction_reply("About two minutes.", chat_id, state, "en")
    state = reply["row_metadata"]["speaking_setup"]
    assert state["step"] == "deadline" and state["duration"] == {"min_seconds": 120, "max_seconds": 120}
    assert reply["answer"] == "Do you have a date in mind for this recording?"


def test_introduction_keeps_later_details_while_the_audience_is_still_unknown():
    from services import speaking_setup

    state = {**speaking_setup.initial_introduction("pl"), "topic": "Godziny otwarcia biblioteki", "step": "audience"}
    reply = speaking_setup.introduction_reply(
        "Będę mówić na scenie. Mam na wystąpienie pięć minut. Czuję się spokojnie.", "chat", state, "pl",
    )
    state = reply["row_metadata"]["speaking_setup"]
    assert reply["answer"] == "Kto będzie na widowni?"
    assert state["step"] == "audience" and "audience" not in state
    assert state["duration"] == {"min_seconds": 300, "max_seconds": 300}
    assert state["feeling"] == "spokojnie"
    reply = speaking_setup.introduction_reply(
        "Będę mówić do rady biblioteki. Chcę, żeby zatwierdzili próbne otwarcie w niedzielę.", "chat", state, "pl",
    )
    state = reply["row_metadata"]["speaking_setup"]
    assert state["audience"] == "rady biblioteki" and state["step"] == "format"
    reply = speaking_setup.introduction_reply("Prezentacja.", "chat", state, "pl")
    assert reply["row_metadata"]["speaking_setup"]["step"] == "deadline"


@pytest.mark.parametrize("speech, expected", [
    ("I'll have 5–7 minutes.", {"min_seconds": 300, "max_seconds": 420}),
    ("Mam na wystąpienie pół godziny.", {"min_seconds": 1800, "max_seconds": 1800}),
    ("The meeting is 45 minutes. I speak for 2.5 minutes.", {"min_seconds": 150, "max_seconds": 150}),
    ("I'm giving a twenty-five-minute talk.", {"min_seconds": 1500, "max_seconds": 1500}),
    ("I have a 30-minute meeting on Friday.", None),
])
def test_speaking_duration_measures_the_speakers_slot(speech, expected):
    from services.speaking_intro_answers import speech_duration

    assert speech_duration(speech) == expected


def test_introduction_can_use_facts_and_pause_for_a_side_question():
    from services import speaking_intro_answers, speaking_setup

    message = "I cover the pilot. The whole meeting is 45 minutes. Can I share slides?"
    proposal = speaking_intro_answers._validated_proposal({
        "intent": "side", "recall": "", "topic_label": "Launching our summer campaign",
        "facts": [{"field": "topic", "quote": "I cover the pilot"},
                  {"field": "resource", "quote": "I have practised the whole talk"},
                  {"field": "duration", "quote": "The whole meeting is 45 minutes"}],
    }, message)
    reply = speaking_setup.introduction_reply(message, "chat", speaking_setup.initial_introduction("en"), "en",
                                              proposal=proposal, turn="speaker-turn")
    state = reply["row_metadata"]["speaking_setup"]
    assert "Use the paperclip" in reply["answer"]
    assert state["step"] == "audience" and state["topic"] == "I cover the pilot"
    assert state["topic_label"] == "I cover the pilot"
    assert not state.get("audience") and "resource" not in state and "duration" not in state
    assert state["sources"]["topic"]["turn"] == "speaker-turn"


def test_intro_readiness_skips_and_keeps_delivery_separate():
    from services import speaking_setup

    saved = {"introduction": True, "coaching_started": True, "step": "practice", "readiness_before": None}
    reply = speaking_setup.coaching_readiness("Zakończ trening", "chat", saved, "pl")
    pending = reply["row_metadata"]["speaking_setup"]
    assert reply["answer"] == "Na ile czujesz, że możesz teraz wystąpić?"
    assert "Mogę wystąpić" in reply["row_metadata"]["speaking_choices"]
    assert speaking_setup.coaching_readiness("Mówiłem wolniej", "chat", pending, "pl") is None
    after = speaking_setup.coaching_readiness("Mogę wystąpić", "chat", pending, "pl")["row_metadata"]["speaking_setup"]
    assert after["readiness_after"] == "ready" and after["readiness_change"] is None


def test_introduction_resumes_after_confirming_a_spoken_deadline():
    from datetime import datetime, timezone

    from services import speaking_setup

    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    chat = "deadline-intro"
    intro = speaking_setup.initial_introduction("en")
    reply = speaking_setup.introduction_reply("I have a talk on Friday about the new policy.", chat, intro, "en", now=now)
    date = reply["row_metadata"]["speaking_setup"]
    assert date["step"] == "deadline" and date["open_deadline"]
    assert date["topic"].endswith("the new policy.")
    reply = speaking_setup.introduction_reply("2026-12-11 13:00 Europe/Warsaw", chat, date, "en", now=now)
    state = reply["row_metadata"]["speaking_setup"]
    assert state["step"] == "audience" and state["deadline"]["time"] == "13:00"
    assert reply["suggested_actions"] == []


def test_archived_scope_retrieves_an_exactly_named_recording_or_waits_for_permission():
    database = FakeDB()
    chats = [{"id": "archived-chat", "arc_id": "project-a", "title": "Board Update", "archived_at": "yesterday"},
             {"id": "other-chat", "arc_id": "project-b", "title": "Quarterly Results"}]
    retired = {"id": "private", "legacy_place": "principles", "title": "Principles", "archived_at": "yesterday"}
    with patch("services.own_chats.read_chats", return_value=[retired]), \
            patch("services.speaker_insights.scoped_answer", return_value=None) as insight:
        speaking_coach.personal_recording_scope(database, USER, "What patterns do you notice in my speaking?", [], "en")
        assert insight.call_args.args[-1] == []
    with patch("services.own_chats.read_chats", return_value=chats):
        offer, _, scope = speaking_coach.personal_recording_scope(database, USER, "What patterns do you notice in my speaking?", [], "en")
        rows = [{"kind": "text", "role": "bot", "metadata": offer["row_metadata"]}]
        accepted = speaking_coach.personal_recording_scope(database, USER, "Include archived chats", rows, "en")
        named = speaking_coach.personal_recording_scope(database, USER, "How did I sound in Board Update?", [], "en")
    with patch("services.own_chats.read_chats", return_value=chats[:1]):
        no_clip, _, _ = speaking_coach.personal_recording_scope(database, USER, "How do I sound?", [], "en")
    assert offer["suggested_actions"] == ["include_archived_chats", "focus_this_chat"]
    assert scope == frozenset()
    assert accepted[0] is None
    assert accepted[2] == frozenset({"project-a"})
    assert named[0] is None
    assert named[2] == frozenset({"project-a"})
    assert no_clip["suggested_actions"] == ["record_short_clip"]
    assert database.takes.calls["many"] == 0


@pytest.mark.parametrize(("first", "timing", "timing_question", "offer_words"), [
    ("i wanna learn how to be less stressed before the speech", "the one I need to give soon!",
     "When is the speech?", "record a Take"),
    ("Chcę się mniej stresować przed wystąpieniem.", "Już niedługo!",
     "Kiedy jest wystąpienie?", "nagraj tu próbę"),
])
def test_typed_speech_preparation_offers_a_take_without_consulting_older_recordings(
    first, timing, timing_question, offer_words,
):
    from services.chat_query import _librarian

    database = FakeDB()
    with patch("services.llm.chat_complete", side_effect=AssertionError("no recording to assess")):
        initial, initial_intent = _librarian(database, USER, first, [], _config())
        repeated, _ = _librarian(database, USER, first, [
            {"role": "user", "content": first},
            {"role": "assistant", "content": initial["answer"]},
        ], _config())
        follow_up, follow_up_intent = _librarian(database, USER, timing, [
            {"role": "user", "content": first},
            {"role": "assistant", "content": "Which talk do you mean?"},
        ], _config())

    assert initial_intent == follow_up_intent == "speaking_coach"
    assert timing_question in initial["answer"]
    assert "?" not in repeated["answer"]
    assert not any(term in initial["answer"] for term in ("breath", "wydech"))
    assert offer_words in follow_up["answer"] and "?" not in follow_up["answer"]
    for reply in (initial, follow_up):
        assert reply["suggested_action"] == "start_first_recording"
        assert reply["show_record_ui"] is False
        assert not reply.get("row_metadata")
    assert database.takes.calls == {"index": 0, "many": 0, "slides": 0}


def test_the_coach_uses_the_speakers_memory_without_exposing_it():
    database = FakeDB()
    database.get_speaker_memory = lambda _uid: {"note": "- Concrete examples help this speaker."}
    captured = []
    def generate(**kwargs):
        captured.append(kwargs)
        return _result("Your examples make the idea concrete.")
    with patch("services.llm.chat_complete", generate):
        response = speaking_coach.answer(database, USER, "What is my strongest point?", app_config=_config())
    assert response is not None
    assert "Concrete examples help this speaker." in captured[0]["system"]
    assert "Concrete examples help this speaker." not in json.dumps(response)
    assert response[1]["model_calls"] == 1


def test_sparse_and_rich_contexts_are_explicit():
    speaking_coach.clear_cache()
    captured = []

    def generate(**kwargs):
        captured.append(kwargs)
        return _result("We can start with one small experiment and see what you notice.")

    with patch("services.llm.chat_complete", generate):
        result = speaking_coach.answer(
            FakeDB(rich=False), USER, "how should I begin?", history=[],
            app_config=_config(),
        )
    assert result is not None
    assert "sparse cold start" in captured[0]["system"]
    assert result[1]["evidence_count"] == 0

    speaking_coach.clear_cache()
    captured.clear()
    rich_database = FakeDB(rich=True)
    with patch("services.llm.chat_complete", generate):
        result = speaking_coach.answer(
            rich_database, USER, "what changed in my opening across my talks?", history=[],
            app_config=_config(),
        )
    assert result is not None
    system = captured[0]["system"]
    assert "progression" in system
    assert "earlier spoken passage" in system
    assert "more recent spoken passage" in system
    assert result[1]["project_count"] == 2
    assert result[1]["take_count"] == 3
    assert rich_database.takes.calls["slides"] == 1


def test_rich_context_is_owner_scoped_and_has_no_project_chat():
    speaking_coach.clear_cache()
    database = FakeDB(rich=True)
    captured = []

    def generate(**kwargs):
        captured.append(kwargs)
        return _result("The newer opening gives us something concrete to explore.")

    with patch("services.llm.chat_complete", generate):
        result = speaking_coach.answer(
            database, USER, "what changed?", history=[], app_config=_config(),
        )
    assert result is not None
    system = captured[0]["system"]
    assert "FOREIGN PRIVATE TRANSCRIPT" not in system
    assert not database.lounge_was_read
    assert "private admin" not in system.lower()
    context_only = system.lower().split("longitudinal context", 1)[-1]
    assert "kpi" not in context_only
    assert "score" not in context_only


def test_screen_history_drops_project_bubbles_when_metadata_is_present():
    from services.chat_query import screen_history

    assert screen_history([
        {"role": "assistant", "content": "project-only",
         "metadata": {"arc_id": "project-a"}},
        {"role": "assistant", "content": "coach-safe"},
    ]) == [{"role": "assistant", "content": "coach-safe"}]


@pytest.mark.parametrize(
    ("question", "generated", "language_marker"),
    [
        ("What changed in my opening overall?", "Your opening is clearer now.", "English (en)"),
        ("Co ogólnie zmieniło się w moim początku?", "Twój początek jest teraz jaśniejszy.", "Polish (pl)"),
    ],
)
def test_content_language_is_preserved_for_english_and_polish(
    question, generated, language_marker,
):
    speaking_coach.clear_cache()
    captured = []

    def generate(**kwargs):
        captured.append(kwargs)
        return _result(generated)

    with patch("services.llm.chat_complete", generate):
        result = speaking_coach.answer(
            FakeDB(rich=True), USER, question, history=[], app_config=_config(),
        )
    assert result is not None
    assert language_marker in captured[0]["system"]
    assert result[1]["model_calls"] == 1
    assert result[1]["total_latency_ms"] == (
        result[1]["retrieval_ms"] + result[1]["model_duration_ms"]
    )


def test_cache_refreshes_and_respects_the_read_budget():
    speaking_coach.clear_cache()
    database = FakeDB(rich=True)
    config = _config()
    first = speaking_coach.build_context(database, USER, app_config=config)
    second = speaking_coach.build_context(database, USER, app_config=config)
    assert not first.cache_hit
    assert second.cache_hit
    assert database.takes.calls["many"] == 1
    assert database.takes.calls["slides"] == 1

    database.takes.index_rows.append({
        "id": "a3", "user_id": USER, "arc_id": "project-a",
        "take_index": 3, "created_at": "2026-04-01", "status": "completed",
    })
    third = speaking_coach.build_context(database, USER, app_config=config)
    assert not third.cache_hit
    assert database.takes.calls["many"] == 2

    speaking_coach.invalidate(USER)
    fourth = speaking_coach.build_context(database, USER, app_config=config)
    assert not fourth.cache_hit

    speaking_coach.clear_cache()
    with patch.object(speaking_coach.time, "monotonic", side_effect=(100.0, 100.0, 102.0)):
        fresh = speaking_coach.build_context(
            database, USER,
            app_config=_config(SPEAKING_COACH_CONTEXT_CACHE_TTL_SECONDS=1),
        )
        warm = speaking_coach.build_context(
            database, USER,
            app_config=_config(SPEAKING_COACH_CONTEXT_CACHE_TTL_SECONDS=1),
        )
        stale = speaking_coach.build_context(
            database, USER,
            app_config=_config(SPEAKING_COACH_CONTEXT_CACHE_TTL_SECONDS=1),
        )
    assert not fresh.cache_hit
    assert warm.cache_hit
    assert not stale.cache_hit

    speaking_coach.clear_cache()
    bounded = speaking_coach.build_context(
        FakeDB(rich=True), USER,
        app_config=_config(SPEAKING_COACH_MAX_DB_READS=3),
    )
    assert bounded.db_reads == 3
    assert bounded.budget_exceeded


def test_cached_evidence_loses_a_withdrawn_take_and_its_ideal_text_immediately():
    speaking_coach.clear_cache()
    database = FakeDB(rich=True)
    first = speaking_coach.build_context(database, USER, app_config=_config())
    assert any("concise opening" in item.text for item in first.evidence)
    with patch("services.speaker_lookup._takes_in_force",
               side_effect=lambda _db, rows: {r["id"] for r in rows if r["id"] != "a2"}):
        refreshed = speaking_coach.build_context(database, USER, app_config=_config())
    assert not refreshed.cache_hit
    assert not any("concise opening" in item.text or "shorter and clearer" in item.text
                   for item in refreshed.evidence)


def test_forbidden_generated_output_falls_back():
    speaking_coach.clear_cache()
    calls = []

    def generate(**kwargs):
        calls.append(kwargs)
        return _result("Your score is 9.")

    with patch("services.llm.chat_complete", generate):
        result = speaking_coach.answer(
            FakeDB(rich=False), USER, "how am I doing?", history=[],
            app_config=_config(),
        )
    assert result is None
    assert len(calls) == 1


def _saved_projects(*takes):
    database = FakeDB(rich=False)
    database.takes.sessions = {}
    for take in takes:
        database.takes.sessions.setdefault(take["arc_id"], []).append(take)
        database.takes.index_rows.append({key: value for key, value in take.items()
                                          if key != "slide_transcripts"})
    return database


def _named_take(title, arc, number, created_at, text, *, deck=None):
    take = _take(f"{arc}-take-{number}", arc, created_at, text, index=number)
    take["intake_context"]["topic"] = title
    if deck:
        take["intake_context"]["slides"] = [{"id": value, "title": value} for value in deck]
    return take


def _reference(system, phrase):
    return next(match[1] for line in system.splitlines()
                if phrase in line and (match := re.match(r"- \[(E\d+);", line)))


@pytest.mark.parametrize(("transcript", "expected"), [
    ("Modlitwa daje mi oparcie przed rozmową. Jutro poproszę o szczerą opinię.", True),
    ("Kolega powiedział: „To ważna rozmowa. Modlitwa daje mi oparcie.” Jutro poproszę o szczerą opinię.", False),
])
def test_only_the_speakers_own_support_is_highlighted_in_the_reflection(transcript, expected):
    take = _named_take("Prośba o opinię", "opinion", 1, "2026-01-01", transcript)
    database = _saved_projects(take)

    def generate(**kwargs):
        assert ("Speaker's explicitly stated source of support" in kwargs["system"]) is expected
        return _result("Mówisz o tym, że jutro poprosisz o szczerą opinię.")

    with patch("services.llm.chat_complete", generate), patch("services.llm.embed", return_value=None):
        assert speaking_coach.answer(
            database, USER, "Co zauważasz o mnie w nagraniu Prośba o opinię?",
            app_config=_config(),
        )


def test_named_older_talk_uses_exact_take_and_hybrid_retrieval():
    from services.chat_query import _librarian

    speaking_coach.clear_cache()
    selected = _named_take("School Garden", "garden", 1, "2025-01-01", "")
    selected["intake_context"].update(
        audience="student council",
        strategic_context="Desired call to action: Approve a garden trial.",
    )
    exact_words = "We can water the raised beds after class."
    selected["slide_transcripts"] = [
        {"index": 0, "transcript": "I'd like you to hear our garden plan. " * 40},
        {"index": 1, "transcript": exact_words},
    ]
    later_takes = [_named_take("School Garden", "garden", number, f"2025-01-0{number}",
                              "THIS IS A DIFFERENT TAKE.") for number in range(2, 7)]
    newer_projects = [_named_take(f"School Club {i}", f"new-{i}", 1, f"2026-01-0{i}",
                                  "DIFFERENT PROJECT.") for i in range(1, 6)]
    db = _saved_projects(selected, *later_takes, *newer_projects)
    db.ideal["garden"] = {
        "source_take_session_id": "garden-take-6",
        "payload": {"text": "The current garden proposal."},
    }
    provider_inputs = []

    def embed(texts, **_kwargs):
        provider_inputs.extend(texts)
        return [[1.0, 0.0], *([1.0, 0.0] if exact_words in text else [0.0, 1.0]
                              for text in texts[1:])]

    def generate(**kwargs):
        prompt = kwargs["system"]
        assert "student council" in prompt and "Approve a garden trial." in prompt
        assert "THIS IS A DIFFERENT TAKE" not in prompt and "DIFFERENT PROJECT" not in prompt
        return _result("You made the upkeep sound manageable.", [_reference(prompt, exact_words), "E999"])

    question = "What makes the upkeep feel manageable in School Garden Take 1?"
    config = _config(SPEAKING_COACH_MAX_EVIDENCE=2)
    with patch("services.llm.embed", embed), patch("services.llm.chat_complete", generate):
        reply, intent = _librarian(db, USER, question, [], config)
        follow_up = speaking_coach.answer(
            db, USER, "What about the ending?", history=[{"role": "user", "content": question}],
            app_config=config,
        )
    assert intent == "speaking_coach"
    debug = reply["debug"]
    assert debug["scope"] == "resolved" and debug["take_count"] == 1 and debug["semantic_search"]
    assert reply["answer"] == "You made the upkeep sound manageable."
    assert reply["bubbles"] == [reply["answer"]]
    assert follow_up is not None and follow_up[0]["answer"] == reply["answer"]
    assert "coach_moment" not in reply.get("row_metadata", {})
    assert any("The current garden proposal." in item for item in provider_inputs)
    assert any("Lead with the customer problem." in item for item in provider_inputs)
    assert not any("DIFFERENT PROJECT" in item or "THIS IS A DIFFERENT TAKE" in item
                   for item in provider_inputs)


def test_similar_talks_are_disambiguated_before_retrieval():
    speaking_coach.clear_cache()
    db = _saved_projects(
        _named_take("Board Update", "board", 1, "2026-01-01", "Unrelated board words."),
        _named_take("Board Update Europe", "europe", 1, "2025-01-01", "The Europe remarks."),
    )
    question = "What should I change in my presentation?"
    with patch("services.llm.chat_complete", side_effect=AssertionError("ask before generating")):
        unclear = speaking_coach.answer(db, USER, question, app_config=_config())
    assert unclear is not None and unclear[1]["scope"] == "clarify"
    assert unclear[0]["answer"].endswith("?")
    assert db.takes.calls["many"] == 0 and db.takes.calls["slides"] == 0

    def generate(**kwargs):
        assert "The Europe remarks." in kwargs["system"]
        assert "Unrelated board words." not in kwargs["system"]
        assert any(question in row["content"] for row in kwargs["messages_override"])
        return _result("Let’s focus on the Europe remarks.")

    with patch("services.llm.embed", return_value=None), patch("services.llm.chat_complete", generate):
        scoped = speaking_coach.answer(
            db, USER, "Board Update Europe", history=[{"role": "user", "content": question}],
            app_config=_config(),
        )
    assert scoped is not None and scoped[1]["project_count"] == 1

    with patch("services.llm.chat_complete", side_effect=AssertionError("the requested Take is absent")):
        unavailable = speaking_coach.answer(db, USER, "Board Update Europe Take 4", app_config=_config())
    assert unavailable is not None and unavailable[1]["scope"] == "unavailable"
    assert db.takes.calls["slides"] == 1


def test_selected_take_supplies_passage_and_delivery_without_shared_feedback():
    from services.llm_config import SPEC_SPEAKING_COACH_TAKE

    speaking_coach.clear_cache()
    words = "Please approve the pilot today."
    selected = _named_take("Campus Pitch", "campus", 1, "2026-01-01", words)
    later = _named_take("Campus Pitch", "campus", 2, "2026-01-02", "LATER TAKE WORDS")
    db = _saved_projects(selected, later)
    reads = []

    def snippets(ids):
        reads.append(ids)
        return {selected["id"]: [
            {"id": "selected-clip", "session_id": selected["id"], "transcript": words,
             "metrics": {"wpm": 188, "pause_ratio": 0.04, "stickiness": {"composite": 0.9}}},
            {"session_id": later["id"], "transcript": "LATER TAKE WORDS",
             "metrics": {"vocal_cues": ["UNRELATED LOUD ENDING"]}},
        ]}

    def generate(**kwargs):
        assert kwargs["spec"] is SPEC_SPEAKING_COACH_TAKE
        prompt = kwargs["system"]
        line = next(line for line in prompt.splitlines() if "; delivery_cues;" in line)
        assert "Take 1" in line and words in line
        assert "pace: a bit fast" in line
        assert "188" not in line and "stickiness" not in line
        assert "UNRELATED LOUD ENDING" not in prompt and "LATER TAKE WORDS" not in prompt
        assert "shared_coach_feedback" not in prompt
        reference = _reference(prompt, "Delivery across the whole passage")
        return _result("You made the request directly and spoke quickly. Where could you give it more room?",
                       [reference], practise=True)

    with (
        patch.object(db, "get_snippets_by_sessions", snippets, create=True),
        patch.object(db, "list_sent_coach_take_words", return_value=[]),
        patch.object(db, "list_shared_moment_answers", return_value=[]),
        patch("services.llm.embed", return_value=None),
        patch("services.llm.chat_complete", generate),
    ):
        result = speaking_coach.answer(
            db, USER, "What can you tell me about my delivery in Campus Pitch Take 1?",
            app_config=_config(),
        )
    assert reads == [[selected["id"]]]
    assert result is not None
    assert "/chat/take/" not in result[0]["answer"]
    assert result[0]["row_metadata"] == {
        "speaking_recording_focus": {
            "arc_id": "campus", "take_session_id": selected["id"], "snippet_id": "selected-clip",
        },
    }
    from services import chat_practice, chat_query

    _, saved = chat_query._chat_turn_rows(
        db, USER, "Look at my delivery", result[0]["answer"],
        row_metadata=result[0]["row_metadata"], place="speaking",
    )
    assert saved[1]["metadata"][chat_practice.SIGNATURE]
    opening = {**snippets([selected["id"]])[selected["id"]][0], "id": "other-clip",
               "transcript": "ANOTHER CLIP FROM THE SAME TAKE."}
    saved_rows = [saved[1], saved[0]]
    with (
        patch.object(db, "get_snippets_by_sessions", return_value={selected["id"]: [
            opening, snippets([selected["id"]])[selected["id"]][0],
        ]}, create=True),
        patch.object(db, "get_lounge_messages_page", return_value=saved_rows),
        patch("services.llm.embed", return_value=None),
        patch("services.llm.chat_complete") as model,
    ):
        def continue_same_clip(**kwargs):
            assert words in kwargs["system"]
            assert "ANOTHER CLIP" not in kwargs["system"]
            assert "LATER TAKE WORDS" not in kwargs["system"]
            return _result("Try the same line with a pause before the request.")

        model.side_effect = continue_same_clip
        follow_up = speaking_coach.answer(db, USER, "Can we practise it?", app_config=_config())
    assert follow_up is not None
    assert follow_up[0]["row_metadata"][chat_practice.RECORDING_FOCUS]["snippet_id"] == "selected-clip"


def test_comparison_grounds_the_same_slide_without_feedback():
    speaking_coach.clear_cache()
    first = _named_take("Campus Pitch", "campus", 1, "2026-01-01", "", deck=["ask", "plan"])
    second = _named_take("Campus Pitch", "campus", 2, "2026-01-02", "", deck=["plan", "ask"])
    first["slide_transcripts"] = [
        {"index": 0, "transcript": "Please support the idea."},
        {"index": 1, "transcript": "Unrelated archived plan."},
    ]
    second["slide_transcripts"] = [
        {"index": 0, "transcript": "The proposed layout is small."},
        {"index": 1, "transcript": "Please approve the pilot today."},
    ]
    db = _saved_projects(first, second)

    def snippets(_ids):
        return {first["id"]: [
            {"session_id": first["id"], "transcript": "Please support the idea.",
             "metrics": {"vocal_cues": ["Steady delivery on the ask."]}},
            {"session_id": first["id"], "transcript": "Unrelated archived plan.",
             "metrics": {"vocal_cues": ["Quicker delivery on the plan."]}},
        ]}

    def generate(**kwargs):
        prompt = kwargs["system"]
        assert "earlier spoken passage: Please support the idea." in prompt
        assert "more recent spoken passage: Please approve the pilot today." in prompt
        assert "Steady delivery on the ask." in prompt
        assert "Quicker delivery on the plan." not in prompt
        assert "Unrelated archived plan." not in prompt
        assert "shared_coach_feedback" not in prompt
        return _result("Your ask now names the decision.", [_reference(prompt, "earlier spoken passage:")])

    with (
        patch.object(db, "get_snippets_by_sessions", snippets, create=True),
        patch.object(db, "list_sent_coach_take_words", return_value=[]),
        patch.object(db, "list_shared_moment_answers", return_value=[]),
        patch("services.llm.embed", return_value=None),
        patch("services.llm.chat_complete", generate),
    ):
        result = speaking_coach.answer(
            db, USER, "Compare slide 2 in Campus Pitch between Takes 1 and 2.",
            app_config=_config(),
        )
    assert result is not None
    assert not result[1]["semantic_search"]
    assert result[0]["answer"] == "Your ask now names the decision."
    assert "coach_moment" not in result[0].get("row_metadata", {})


def test_missing_feedback_uses_one_relevant_library_exercise():
    speaking_coach.clear_cache()
    db = _saved_projects(_named_take("Campus Pitch", "campus", 1, "2026-01-01",
                                    "Please approve the pilot today."))
    catalogue = [
        {"title": "Land the full stop", "instruction": "Pause after your request.",
         "acoustic_problem_tags": ["rushing"]},
        {"title": "Clear syllables", "instruction": "Separate your words.",
         "acoustic_problem_tags": ["word_compression"]},
    ]

    def generate(**kwargs):
        prompt = kwargs["system"]
        assert "Land the full stop" in prompt and "Pause after your request." in prompt
        assert "Clear syllables" not in prompt
        assert "shared_coach_feedback" not in prompt
        return _result("Try Land the full stop. Pause after your request.")

    with (
        patch.object(db, "list_active_diagnostic_exercises", return_value=catalogue, create=True),
        patch.object(db, "list_sent_coach_take_words", return_value=[]),
        patch.object(db, "list_shared_moment_answers", return_value=[]),
        patch("services.llm.chat_complete", generate),
    ):
        result = speaking_coach.answer(
            db, USER, "What exercise can I try for rushing in Campus Pitch?", app_config=_config(),
        )
    assert result is not None and "Pause after your request." in result[0]["answer"]
    assert result[0]["answer"] == "Try Land the full stop. Pause after your request."



def test_last_two_recordings_get_one_sayable_line_in_speaking_coach_text():
    speaking_coach.clear_cache()
    pitch = _named_take("Board pitch", "board", 1, "2026-11-20", "I’m asking for approval today.")
    demo = _named_take("Demo", "demo", 2, "2026-11-21", "I think we could maybe start the pilot with support.")
    old = _named_take("Demo", "demo", 1, "2026-11-19", "Old wording outside the comparison.")
    database = _saved_projects(pitch, demo, old)

    def generate(**kwargs):
        prompt = kwargs["system"]
        assert "I’m asking for approval today." in prompt
        assert "start the pilot with support." in prompt
        assert "Old wording outside the comparison." not in prompt
        source = _reference(prompt, "I think we could maybe")
        wording = kwargs["response_format_override"]["json_schema"]["schema"]["properties"]["wording"]
        assert wording["type"] == "object"
        assert source in wording["properties"]["source"]["enum"]
        return _result("In the demo, lead with the recommendation.", [source], wording={
            "words": "I recommend we start the pilot with support.", "delivery": None, "source": source,
            "arc_id": "a-model-cannot-choose-an-id",
        })

    with patch("services.llm.embed", return_value=None), patch("services.llm.chat_complete", generate):
        result = speaking_coach.answer(database, USER,
            "Across my last two recordings, what would make me sound more confident?", app_config=_config())
    assert result is not None
    assert not result[0].get("row_metadata")
    assert result[0]["answer"].split("\n\n")[-1] == "I recommend we start the pilot with support."


def test_delivery_question_with_only_a_transcript_asks_for_audio():
    speaking_coach.clear_cache()
    take = _named_take("Pilot", "pilot", 1, "2026-11-21", "Zacznijmy w piątek.")
    database = _saved_projects(take)

    with patch("services.llm.chat_complete", side_effect=AssertionError("a transcript has no vocal cues")):
        result = speaking_coach.answer(database, USER, "Czy na końcu brzmiałem pewnie?", app_config=_config())
    assert result is not None
    assert result[0]["suggested_actions"] == ["record_short_clip"]

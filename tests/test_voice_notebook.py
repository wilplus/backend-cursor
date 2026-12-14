"""
STORY    As the founder, I want to say or type a note into a private notebook
         in the Lounge, so that Will learns from what I think between Takes
         and nobody else reads it.
OUTCOME
  O1  Someone without the notebook types "#..." and the chat goes on as
      before, and the app is told the notebook is off (no mic).
  O2  The first note asks the signed question; Yes keeps the waiting note and
      answers "Noted."; Not now keeps nothing.
  O3  A voice note is transcribed under the caller's authorization, the
      hesitations taken out and every other word kept, the recording kept,
      and the thread shows "# " + the words, then "Noted.".
  O4  A note that sounds like a crisis is kept and answered at once with the
      chat's safety reply; before the question is answered it is never asked
      instead of that reply.
  O5  Will reads the notes, only once the person said Yes.
  O6  Every typed "#" is one note, as the small mic's: the Life Panel's old
      tags are notes too, and "#note" is read as "#" (N253).
  O7  While a note is said, its words so far come back, hesitations and
      all, and nothing is kept (N194); streamed, the key to stream is
      given only to someone who said Yes (N396).
  O8  A note the app sends twice under one key (the app closed mid-send)
      is kept and answered once (N194).
  O9  The person fixes a voice note's words: the note and its row in the
      thread change, Will does not answer again, and only their own voice
      note can be fixed (N194).
  O10 Every fifth note that names someone gets the short line "🔒 Security
      disclaimer" under its "Noted."; the others, and notes with no name,
      get nothing more; nothing is changed or deleted (N411 item 3).
  O11 Before any note, once three Takes have their summaries, opening the
      Lounge brings "We spotted a strength!", the strength in one sentence
      and the notebook's ask, once; after Not now, again only after three
      more Takes; after Yes, never; a sentence with a number, or none,
      writes nothing until the next Take (N411 items 1, 5).
  O12 A Yes given on the dump screen writes "Yes" and "Noted." and asks
      nothing; a Yes in the chat still asks "What's on your mind today?"
      (N514).
  O13 Opening the app asks the notebook's state (the dump screen opens on
      its answer, N522): the ring and the Yes are read side by side, and my
      time zone is written only when it changed, not on every open.
  O14 A saved note keeps the privacy reminder, then sales or worry and
      strength responses, with no prompts from the retired features.
PROVES   O14 -> test_saved_notes_keep_follow_ups_in_order_without_reopening_goals
         O1 -> test_without_the_notebook_the_chat_is_unchanged
         O2 -> test_the_first_note_asks_and_yes_keeps_it
         O3 -> test_a_voice_note_is_cleaned_kept_and_shown_with_a_hash
         O4 -> test_a_crisis_note_gets_the_safety_reply
         O5 -> test_will_reads_the_notes_only_after_yes
         O6 -> test_every_typed_hash_is_one_note_as_the_mic
         O7 -> test_the_live_words_come_back_and_nothing_is_kept
         O8 -> test_a_note_sent_twice_is_kept_once
         O9 -> test_a_voice_note_is_fixed_in_the_notebook_and_the_thread
         O10 -> test_every_fifth_note_with_a_name_gets_the_privacy_line
         O11 -> test_a_strength_in_the_takes_opens_the_notebook
         O12 -> test_a_yes_on_the_dump_screen_asks_nothing
         O13 -> test_the_opening_state_reads_side_by_side_and_writes_a_new_zone_only
WHY      Will learning plan, step 1 (founder 2026-10-20, "approved, start
         step 1"; words signed the same day).
"""
import pytest

from services import voice_notebook as nb
from services.voice_notebook import COPY


class _Db:
    def __init__(self):
        self.thread = {}
        self.notes = []
        self.audio = {}
        self.consent = {}

    def insert_lounge_messages(self, user_id, rows):
        for r in rows:
            self.thread.setdefault((user_id, r["client_id"]), {**r, "user_id": user_id})
        return [self.thread[(user_id, r["client_id"])] for r in rows]

    def get_lounge_messages_page(self, user_id, limit=50):
        mine = [r for (u, _), r in self.thread.items() if u == user_id]
        return list(reversed(mine))[:limit]

    def insert_voice_note(self, row):
        note = {**row, "id": f"n{len(self.notes) + 1}", "created_at": "2026-10-20T10:00:00"}
        self.notes.append(note)
        return note

    def insert_voice_note_audio(self, note_id, user_id, content_type, audio):
        self.audio[note_id] = audio
        return True

    def list_voice_notes(self, user_id, limit=20):
        return [n for n in self.notes if n["user_id"] == user_id][-limit:]

    def get_voice_notebook_consent(self, user_id):
        return self.consent.get(user_id)

    def save_voice_notebook_consent(self, user_id, decision):
        self.consent[user_id] = {"decision": decision}
        return True

    def get_lounge_message_by_client_id(self, user_id, client_id):
        return self.thread.get((user_id, client_id))

    def rewrite_lounge_message(self, user_id, client_id, body, metadata, at=None):
        row = self.thread.get((user_id, client_id))
        if row:
            row.update(body=body, metadata=metadata)
        return row

    def update_voice_note_text(self, user_id, note_id, text):
        mine = [n for n in self.notes if n["id"] == note_id and n["user_id"] == user_id]
        for n in mine:
            n["text_clean"] = text
        return bool(mine)

    def bodies(self, user_id="u"):
        return [r["body"] for r in reversed(self.get_lounge_messages_page(user_id))]


class _Adapter:
    def __init__(self, text):
        self.text, self.calls = text, 0

    def transcribe_audio(self, audio, filename, **_):
        self.calls += 1
        return {"text": self.text, "language": "en"}

    def open_live_transcription(self, **_):
        self.calls += 1
        return {"value": "ek_live", "expires_at": 1, "model": "m", "rate": 24000}


@pytest.fixture
def founder(monkeypatch):
    monkeypatch.setattr("services.rings.feature_is_on_for_user",
                        lambda feature, user, database=None: user == "u")


def _type(db, text):
    turn = nb.chat_turn(db, "u", text)
    if turn:  # what persist_chat_turn writes for the turn
        db.insert_lounge_messages("u", [
            {"client_id": f"me-{text}", "role": "user", "body": text, "metadata": None},
            {"client_id": f"bot-{text}", "role": "bot", "body": turn["answer"],
             "metadata": turn["row_metadata"]}])
    return turn


def test_without_the_notebook_the_chat_is_unchanged(founder):
    db = _Db()
    assert nb.chat_turn(db, "someone", "#an idea") is None
    assert nb.state(db, "someone")["enabled"] is False
    assert nb.chat_turn(db, "u", "how do I open my talk?") is None  # not a note
    assert not db.notes


def test_the_first_note_asks_and_yes_keeps_it(founder):
    db = _Db()
    turn = _type(db, "#I rush when the room is quiet")
    assert turn["answer"] == COPY["ask"] and not db.notes

    nb.decide(db, "u", "yes")
    assert [n["text_clean"] for n in db.notes] == ["#I rush when the room is quiet"]
    assert db.bodies()[-2:] == ["Yes", "Noted."]

    assert _type(db, "#second one")["answer"] == "Noted."  # asked once

    other = _Db()
    _type(other, "#a thought")
    nb.decide(other, "u", "not_now")
    assert not other.notes and other.bodies()[-1] == "Not now"


def test_a_voice_note_is_cleaned_kept_and_shown_with_a_hash(founder):
    db = _Db()
    nb.decide(db, "u", "yes")
    adapter = _Adapter("Um, I think the the opening needs a story, uh, first")
    rows = nb.add_voice_note(db, "u", adapter, b"webm", filename="n.webm",
                             content_type="audio/webm", duration_ms=9000)
    words = db.notes[0]["text_clean"]
    assert "Um" not in words and "uh" not in words and "the the" not in words
    assert "opening needs a story" in words
    assert db.audio[db.notes[0]["id"]] == b"webm"
    assert [r["body"] for r in rows] == [f"# {words}", "Noted."]

    with pytest.raises(nb.NotebookError):  # up to five minutes
        nb.add_voice_note(db, "u", adapter, b"x", filename="n.webm",
                          content_type="audio/webm", duration_ms=400_000)


def test_a_tap_on_the_mic_is_no_words_and_nothing_is_kept(founder):
    """Audio under the provider's minimum is "no words heard" (422, which the
    app does not send again), never a 500."""
    from services.openai_service import AudioTooShort

    class _Tap(_Adapter):
        def transcribe_audio(self, audio, filename, **_):
            raise AudioTooShort("Transcription failed: audio_too_short")

    db = _Db()
    nb.decide(db, "u", "yes")
    with pytest.raises(nb.NotebookError) as refused:
        _note(db, _Tap(""))
    assert (refused.value.code, refused.value.status) == ("NO_WORDS", 422)
    assert not db.notes and not db.audio
    assert nb.preview(db, "u", _Tap(""), b"piece", filename="p.webm") == ""


def test_a_crisis_note_gets_the_safety_reply(founder):
    db = _Db()
    nb.decide(db, "u", "yes")
    turn = _type(db, "#I want to die before this talk")
    assert turn["answer"] != "Noted." and "emergency" in turn["answer"]
    assert db.notes  # kept, it is theirs

    before = _Db()  # not yet asked: the safety reply, never the question
    turn = nb.chat_turn(before, "u", "#I can't go on")
    assert "emergency" in turn["answer"] and not before.notes


def test_will_reads_the_notes_only_after_yes(founder):
    db = _Db()
    db.notes.append({"user_id": "u", "text_clean": "I rush the close",
                     "created_at": "2026-10-20"})
    assert nb.prompt_block(db, "u") == ""
    db.consent["u"] = {"decision": "yes"}
    assert "I rush the close" in nb.prompt_block(db, "u")


def test_every_typed_hash_is_one_note_as_the_mic(founder):
    """N253: "#" is one note; the Life Panel's old tags are notes too, and
    the message box's "# note" is read as "#"."""
    db = _Db()
    db.consent["u"] = {"decision": "yes"}
    assert _type(db, "#mistake I skipped the pause")["answer"] == "Noted."
    assert _type(db, "#note The close needs a story")["answer"] == "Noted."
    assert [n["text_clean"] for n in db.notes] == [
        "#mistake I skipped the pause", "# The close needs a story"]


def _note(db, adapter, key=None):
    return nb.add_voice_note(db, "u", adapter, b"webm", filename="n.webm",
                             content_type="audio/webm", duration_ms=4000, key=key)


def test_the_live_words_come_back_and_nothing_is_kept(founder):
    db = _Db()
    nb.decide(db, "u", "yes")
    before = (len(db.notes), len(db.thread), len(db.audio))
    words = nb.preview(db, "u", _Adapter("um so the opening"), b"piece", filename="p.webm")
    assert words == "um so the opening"
    assert (len(db.notes), len(db.thread), len(db.audio)) == before
    with pytest.raises(nb.NotebookError):  # someone without the notebook
        nb.preview(db, "someone", _Adapter("x"), b"piece", filename="p.webm")
    # Streamed (N396): a short-lived key, only for someone who said Yes.
    assert nb.live_session(db, "u", _Adapter(""))["value"] == "ek_live"
    assert (len(db.notes), len(db.thread), len(db.audio)) == before
    with pytest.raises(nb.NotebookError):
        nb.live_session(_Db(), "u", _Adapter(""))  # not yet consented
    with pytest.raises(nb.NotebookError):
        nb.live_session(db, "someone", _Adapter(""))


def test_a_note_sent_twice_is_kept_once(founder):
    db = _Db()
    nb.decide(db, "u", "yes")
    adapter = _Adapter("slow the first line")
    first = _note(db, adapter, key="note-1234-abcd")
    again = _note(db, adapter, key="note-1234-abcd")
    assert [r["client_id"] for r in again] == [r["client_id"] for r in first]
    assert len(db.notes) == 1 and adapter.calls == 1
    answers = [r for r in db.get_lounge_messages_page("u")
               if r["role"] == "bot" and (r.get("metadata") or {}).get("voice_note")]
    assert len(answers) == 1  # answered once
    _note(db, adapter, key="note-5678-efgh")
    assert len(db.notes) == 2


def test_a_voice_note_is_fixed_in_the_notebook_and_the_thread(founder):
    db = _Db()
    nb.decide(db, "u", "yes")
    mine, _ = _note(db, _Adapter("ask marta for the venue mike"))
    replies = db.bodies().count("Noted.")
    fixed = nb.fix_note(db, "u", mine["client_id"], "# Ask Marta for the venue mic")
    assert fixed["body"] == "# Ask Marta for the venue mic"
    assert db.notes[0]["text_clean"] == "Ask Marta for the venue mic"
    assert db.bodies().count("Noted.") == replies  # Will does not answer again
    noted = next(r for r in db.thread.values() if r["role"] == "bot" and r["body"] == "Noted.")
    for client_id in (noted["client_id"], "not-a-row"):
        with pytest.raises(nb.NotebookError):
            nb.fix_note(db, "u", client_id, "anything")
    with pytest.raises(nb.NotebookError):  # someone else's row
        nb.fix_note(db, "someone", mine["client_id"], "anything")


def test_every_fifth_note_with_a_name_gets_the_privacy_line(founder, monkeypatch):
    db = _Db()
    db.consent["u"] = {"decision": "yes"}
    monkeypatch.setattr(nb, "_names_someone", lambda text, user_id: text[1:2].isupper())
    lines = []
    notes = ["#Anna was late", "#booked the train", "#Piotr ghosted me", "#Tomek said no",
             "#Marta loved it", "#Kasia wants the deck", "#slides done", "#Ola", "#Ewa",
             "#Jan", "#Adam", "#Zofia"]
    for text in notes:
        _type(db, text)
        lines += nb.privacy_after_note(db, "u")
    # Ten notes name someone: the line comes under the fifth and the tenth.
    assert [r["body"] for r in lines] == [COPY["privacy_line"]] * 2
    assert db.bodies().count(COPY["privacy_line"]) == 2
    assert db.bodies()[db.bodies().index(COPY["privacy_line"]) - 1] == "Noted."
    assert [n["text_clean"] for n in db.notes] == notes  # nothing changed
    assert nb.privacy_after_note(db, "u") == []  # read once per note


def test_a_strength_in_the_takes_opens_the_notebook(founder, monkeypatch):
    said = {"text": "In your last three Takes you stayed calm when you lost your place."}
    monkeypatch.setattr("services.take_summary._under_authority",
                        lambda database, take, write: said["text"])
    monkeypatch.setattr("services.plan_flow.onboarding", lambda database, user_id: False)
    monkeypatch.setattr("services.after_take.held", lambda database, user_id, take=None: None)
    db = _Db()

    def take(n):
        db.insert_lounge_messages("u", [{"client_id": f"sum-{n}", "role": "bot", "body": f"Take {n} went well.",
                                         "metadata": {"summary": True, "take_session_id": f"t{n}"}}])

    take(1)
    take(2)
    assert nb.intro_from_takes(db, "u") == []  # two Takes: not yet
    take(3)
    rows = nb.intro_from_takes(db, "u")
    assert [r["body"] for r in rows] == ["We spotted a strength!", said["text"], COPY["ask"]]
    assert rows[-1]["metadata"]["offer"] == nb.OFFER
    assert nb.intro_from_takes(db, "u") == []  # once

    nb.decide(db, "u", "not_now")
    take(4)
    take(5)
    assert nb.intro_from_takes(db, "u") == []  # not three Takes since
    take(6)
    said["text"] = "In your last 3 Takes you scored 8."
    assert nb.intro_from_takes(db, "u") == []  # a number: dropped
    said["text"] = "In your last three Takes you opened with a question."
    assert nb.intro_from_takes(db, "u") == []  # read already: waits for the next Take
    take(7)
    assert nb.intro_from_takes(db, "u")[1]["body"] == said["text"]

    nb.decide(db, "u", "yes")
    assert db.bodies()[-3:] == ["Yes", "Noted.", COPY["first"]]
    take(8)
    take(9)
    take(10)
    assert nb.intro_from_takes(db, "u") == []  # in: never again


def test_a_yes_on_the_dump_screen_asks_nothing(founder):
    dump = _Db()
    nb.decide(dump, "u", "yes", source="dump_screen")
    assert dump.bodies()[-2:] == ["Yes", "Noted."]

    chat = _Db()
    nb.decide(chat, "u", "yes")
    assert chat.bodies()[-1] == "What's on your mind today?"


def test_the_opening_state_reads_side_by_side_and_writes_a_new_zone_only(monkeypatch):
    """Each read answers only once both are being read: one after the
    other, the first would wait for the second and time out."""
    import threading
    from unittest.mock import patch

    from flask import Flask

    import auth
    from routes.v2 import register_domains
    from routes.v2.blueprint import v2_bp
    from services.db import db

    register_domains()
    app = Flask(__name__)
    app.register_blueprint(v2_bp, url_prefix="/v2")
    together = threading.Barrier(2, timeout=5)
    row = {"decision": "yes", "time_zone": "Europe/Warsaw"}
    written = []

    def ring(feature, user, database=None):
        together.wait()
        return True

    def consent(user_id):
        together.wait()
        return dict(row)

    monkeypatch.setattr(auth, "verify_supabase_token", lambda _t: {"sub": "u"})
    monkeypatch.setattr("services.rings.feature_is_on_for_user", ring)
    with patch.object(db, "get_voice_notebook_consent", consent), \
            patch.object(db, "set_voice_notebook_time_zone",
                         lambda u, z: written.append(z) or True):
        client = app.test_client()
        same = client.get("/v2/notebook/state?tz=Europe/Warsaw",
                          headers={"Authorization": "Bearer t"})
        moved = client.get("/v2/notebook/state?tz=Europe/Lisbon",
                           headers={"Authorization": "Bearer t"})
    assert same.get_json() == moved.get_json() == {
        "enabled": True, "consented": True, "max_seconds": nb.MAX_SECONDS}
    assert written == ["Europe/Lisbon"]


def test_saved_notes_keep_follow_ups_in_order_without_reopening_goals(monkeypatch):
    events = []

    def step(name):
        def respond(database, user):
            events.append((name, user))
            return [{"body": name}]
        return respond

    monkeypatch.setattr(nb, "privacy_after_note", step("privacy"))
    monkeypatch.setattr("services.sales_framing.answers_after_note", step("sales"))
    monkeypatch.setattr("services.strengths.after_note", step("strength"))
    assert [row["body"] for row in nb.follow_ups(_Db(), "u")] == ["privacy", "sales", "strength"]
    assert events == [("privacy", "u"), ("sales", "u"), ("strength", "u")]

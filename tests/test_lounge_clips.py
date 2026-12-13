"""
STORY    As a speaker, I want the clips, recordings and slide decks in my Lounge
         to get fresh links from my own recordings only, a coach's video to play
         only while it is their word's current one, and each page to load
         quickly, so that my media plays and I never see another user's.
OUTCOME
  O1  My own clip gets a fresh link; a clip pointing at another user's
      recording is left untouched.
  O2  One page gets fresh clip, recording and deck links and the "new coach
      feedback" flags from one batched read per kind, not one per Take.
  O3  An older page carries no flags, and a failing step (such as decks)
      costs only that step; my clips still refresh.
  O4  A coach's video plays only while it is their word's current one; a
      video they replaced or removed never plays, an older "Later · from your
      coach" bubble is left out, and each bubble says whether it is new.
  O5  My practice tries from several practices on one page all get fresh
      links, and the practices are read side by side, not one after another.
  O6  A request for AI audio can reuse only the practice of the exact authorised moment.
PROVES   O1 -> test_own_clip_is_resigned_and_another_users_is_not
         O2 -> test_one_page_gets_fresh_links_decks_and_flags_from_batched_reads
         O3 -> test_an_older_page_carries_no_flags_and_a_failed_step_costs_only_itself
         O4 -> test_a_coach_video_plays_only_while_it_is_the_word_s_current_one
         O5 -> test_practice_tries_from_several_practices_are_read_side_by_side
         O6 -> test_requested_audio_looks_up_a_practice_for_only_the_authorized_moment
"""
from unittest.mock import Mock

from services.lounge_clips import read_chat_moment, refresh_walk_clips


class _Db:
    def get_snippets_by_session(self, sid):
        return [{"id": "s1", "user_id": "me", "start_offset_ms": 10, "duration_ms": 20},
                {"id": "s2", "user_id": "other"}]


def _msg(snippet):
    return {"kind": "walk_step", "metadata": {
        "take_session_id": "t1", "clip": {"src": "old", "snippet_id": snippet}}}


def test_own_clip_is_resigned_and_another_users_is_not():
    mine, theirs = _msg("s1"), _msg("s2")
    refresh_walk_clips([mine, theirs], "me", _Db(), lambda row: f"fresh-{row['id']}")
    assert mine["metadata"]["clip"] == {"src": "fresh-s1", "snippet_id": "s1",
                                        "start_ms": 10, "duration_ms": 20}
    assert theirs["metadata"]["clip"]["src"] == "old"


def test_chat_moment_is_signed_only_for_the_authorized_exact_take(monkeypatch):
    from services.project_deletion import ProjectDeletionService

    database = Mock(client=None)
    database.takes.v2_get_session.return_value = {
        "id": "t1", "user_id": "me", "arc_id": "project", "take_index": 2,
    }
    snippet = {"session_id": "t1", "start_offset_ms": 1200, "duration_ms": 3800,
               "transcript": "We need a decision by Friday."}
    database.get_snippet_by_id.return_value = snippet
    sign = Mock(return_value="https://audio.example/take?signature=fresh")
    monkeypatch.setattr("services.snippet_audio_url.resolve_snippet_audio_url", sign)
    authorized = Mock(return_value={"t1"})
    monkeypatch.setattr("services.speaker_lookup._takes_in_force", authorized)

    assert read_chat_moment(database, "me", "t1", "s1") == {
        "arc_id": "project", "take_session_id": "t1", "snippet_id": "s1", "take_index": 2,
        "transcript": snippet["transcript"], "audio_url": sign.return_value,
        "start_offset_ms": 1200, "duration_ms": 3800,
    }
    database.takes.v2_get_session.assert_called_once_with("t1", "me")
    database.get_snippet_by_id.assert_called_once_with("s1", user_id="me")
    assert read_chat_moment(database, "other", "t1", "s1") is None
    snippet["session_id"] = "other-take"
    assert read_chat_moment(database, "me", "t1", "s1") is None
    snippet["session_id"] = "t1"
    authorized.return_value = set()
    assert read_chat_moment(database, "me", "t1", "s1") is None
    authorized.return_value = {"t1"}
    monkeypatch.setattr(ProjectDeletionService, "archived_projects", lambda *_: {"project"})
    assert read_chat_moment(database, "me", "t1", "s1") is None
    sign.assert_called_once()


def test_requested_audio_looks_up_a_practice_for_only_the_authorized_moment(monkeypatch):
    database = Mock(client=None)
    database.takes.v2_get_session.return_value = {"id": "t1", "user_id": "me", "arc_id": "project"}
    database.get_snippet_by_id.return_value = {"session_id": "t1", "start_offset_ms": 0, "duration_ms": 3000}
    database.get_confident_voice_practice_by_moment.return_value = {"id": "practice", "kind": "plain"}
    monkeypatch.setattr("services.speaker_lookup._takes_in_force", lambda *_: {"t1"})
    monkeypatch.setattr("services.snippet_audio_url.resolve_snippet_audio_url", lambda *_: "https://media.example/mine.mp3")
    allowed = Mock(return_value=True)
    monkeypatch.setattr("services.take_door.practice_allowed", allowed)

    assert read_chat_moment(database, "other", "t1", "s1", include_practice=True) is None
    database.get_confident_voice_practice_by_moment.assert_not_called()
    own = read_chat_moment(database, "me", "t1", "s1", include_practice=True)
    assert own["practice_id"] == "practice"
    with monkeypatch.context() as change:
        change.setattr("services.ai_page.blocked_clip", lambda *_: True)
        audio = read_chat_moment(database, "me", "t1", "s1", include_practice=True)
        assert audio["listenOnly"] and audio["audio_url"] == own["audio_url"]
        assert "practice_id" not in audio
    database.get_confident_voice_practice_by_moment.assert_called_once_with("t1", "s1", "me")
    allowed.return_value = False
    assert "practice_id" not in read_chat_moment(database, "me", "t1", "s1", include_practice=True)


class _Takes:
    def __init__(self, fail=False):
        self.fail = fail

    def get_arc_sessions_many(self, arcs):
        if self.fail:
            raise RuntimeError("decks down")
        return {"arc1": [{"id": "t1", "user_id": "me", "arc_id": "arc1",
                          "take_index": 1,
                          "intake_context": {"presentation_ref": "s3://b/deck.pdf"}}]}

    def get_slide_transcripts_many(self, sids):
        return {"t1": {"id": "t1", "user_id": "me", "slide_transcripts": [
                    {"index": 1, "transcript": " Then the price. "},
                    {"index": 0, "transcript": "Hello, I am Ana."},
                    {"index": 2, "transcript": ""}]},
                "t2": {"id": "t2", "user_id": "other", "slide_transcripts": [
                    {"index": 0, "transcript": "Someone else's words."}]},
                "t3": {"id": "t3", "user_id": "me", "slide_transcripts": None}}


class _PageDb(_Db):
    """One read of every Take's recordings, one of every project's Takes,
    one of the coach flags — what one Lounge page costs now."""

    def __init__(self, fail_decks=False):
        self.takes = _Takes(fail=fail_decks)
        self.calls = []

    def get_snippet_audio_rows_by_sessions(self, sids):
        self.calls.append(("snippets", tuple(sids)))
        return {"t1": [{"id": "s1", "user_id": "me", "session_id": "t1",
                        "start_offset_ms": 10, "duration_ms": 20,
                        "audio_segment_path": "s3://b/take.webm"}]}

    def get_snippets_by_session(self, sid):
        raise AssertionError("the batch read serves every Take on the page")

    def new_coach_feedback_by_project(self, user_id):
        return {"arc1": True, "arc2": False}


def _page(*messages):
    return {"messages": list(messages), "has_more": False, "oldest_cursor": None}


def test_one_page_gets_fresh_links_decks_and_flags_from_batched_reads(monkeypatch):
    from services import lounge_clips
    monkeypatch.setattr("services.coach_video_storage.refreshed_media_url",
                        lambda ref: f"deck-{ref}")
    clip = _msg("s1")
    take = {"kind": "recording_summary", "metadata": {"session_id": "t1"}}
    theirs = {"kind": "recording_summary", "metadata": {"session_id": "t2"}}
    unsaid = {"kind": "recording_summary", "metadata": {"session_id": "t3"}}
    card = {"kind": "ideal_text", "metadata": {"arc_id": "arc1"}}
    page = _page(clip, take, theirs, unsaid, card)
    db = _PageDb()
    lounge_clips.enrich_page(
        page, "me", db,
        resolve_snippet=lambda row: f"fresh-{row['id']}",
        resolve_ref=lambda ref: f"signed-{ref}", with_flags=True)
    assert clip["metadata"]["clip"]["src"] == "fresh-s1"
    assert take["metadata"]["audio"] == {"src": "signed-s3://b/take.webm"}
    assert take["metadata"]["words"] == ["Hello, I am Ana.", "Then the price."]
    assert "words" not in theirs["metadata"] and "words" not in unsaid["metadata"]
    assert card["metadata"]["deck"] == {"presentation_ref": "deck-s3://b/deck.pdf"}
    assert page["new_coach_feedback"] == {"arc1": True, "arc2": False}
    assert db.calls == [("snippets", ("t1", "t2", "t3"))]


MINE = "11111111-1111-4111-8111-111111111111"
LATER = "33333333-3333-4333-8333-333333333333"
THEIRS = "22222222-2222-4222-8222-222222222222"
K1 = f"coach-feedback/{MINE}/k1.webm"
K2 = f"coach-feedback/{MINE}/k2.webm"


def _signed(key):
    return f"https://acct.r2.example/coach-videos/{key}?X-Amz-Signature=old"


class _CoachDb:
    """The coach's word for my Take: words W2 with video K2, shared at 10:00
    and last changed at 12:00. My later Take has no word of its own; another
    speaker's Take has one."""

    def __init__(self, seen_at=None):
        self.seen_at = seen_at

    def list_owned_take_ids(self, user_id, takes):
        return {MINE, LATER} & set(takes)

    def list_shared_coach_take_words(self, takes):
        words = [{"take_session_id": MINE, "text": "Breathe before the price.",
                  "video_ref": f"s3://coach-videos/{K2}",
                  "shared_at": "2026-10-19T10:00:00+00:00",
                  "updated_at": "2026-10-19T12:00:00+00:00"},
                 {"take_session_id": THEIRS, "text": "Another speaker's word.",
                  "video_ref": f"s3://coach-videos/coach-feedback/{THEIRS}/k9.webm",
                  "shared_at": "2026-10-19T10:00:00+00:00",
                  "updated_at": "2026-10-19T10:00:00+00:00"}]
        return [w for w in words if w["take_session_id"] in takes]

    def list_coach_take_word_seen(self, user_id, takes):
        return {MINE: self.seen_at} if self.seen_at else {}


def _coach(client_id, take, words, video, *, update=True):
    meta = {"step": "coachnote", "author": "coach", "take_session_id": take,
            "video": video}
    if update:
        meta.update(coach_update=True, heading="Later · from your coach")
    return {"client_id": client_id, "kind": "walk_step",
            "body": f"Your coach\n{words}", "metadata": meta}


def test_a_coach_video_plays_only_while_it_is_the_word_s_current_one(monkeypatch):
    """N80 (founder 2026-10-19): one "Later · from your coach" bubble per
    word, a removed or replaced coach video never plays again in the chat,
    and the bubble is "new" until the word is watched. The walk's copy
    stored on a later Take (the walk showed this Take's word there) is
    judged by this Take's word."""
    from services import lounge_clips
    signed = []
    monkeypatch.setattr("services.coach_video_storage.r2_bucket_name", lambda: "coach-videos")
    monkeypatch.setattr("services.coach_video_storage.refreshed_media_url",
                        lambda ref: signed.append(ref) or f"fresh-{ref}")

    def read(db):
        page = _page(
            _coach("older", MINE, "Slow the opening.", _signed(K1)),
            _coach("walk", MINE, "Slow the opening.", _signed(K1), update=False),
            _coach("later-walk", LATER, "Slow the opening.", _signed(K1), update=False),
            _coach("current", MINE, "Breathe before the price.", _signed(K2)),
            _coach("theirs", THEIRS, "Not yours.", "https://elsewhere/v.webm"))
        lounge_clips.enrich_page(page, "me", db, resolve_snippet=lambda row: None,
                                 resolve_ref=lambda ref: None, with_flags=False)
        return {m["client_id"]: m["metadata"] for m in page["messages"]}

    shown = read(_CoachDb())
    assert list(shown) == ["walk", "later-walk", "current", "theirs"]
    assert shown["current"]["video"] == f"fresh-s3://coach-videos/{K2}"
    assert shown["current"]["unseen"] is True
    assert shown["walk"]["video"] is None and shown["walk"]["unseen"] is True
    assert shown["later-walk"]["video"] is None and shown["later-walk"]["unseen"] is True
    assert shown["theirs"]["video"] == "https://elsewhere/v.webm"
    assert "unseen" not in shown["theirs"]
    assert signed == [f"s3://coach-videos/{K2}"]

    watched = read(_CoachDb(seen_at="2026-10-19T13:00:00+00:00"))
    assert watched["current"]["unseen"] is False and watched["walk"]["unseen"] is False
    assert watched["later-walk"]["unseen"] is False


def test_an_older_page_carries_no_flags_and_a_failed_step_costs_only_itself(monkeypatch):
    from services import lounge_clips
    clip = _msg("s1")
    card = {"kind": "ideal_text", "metadata": {"arc_id": "arc1"}}
    page = _page(clip, card)
    lounge_clips.enrich_page(
        page, "me", _PageDb(fail_decks=True),
        resolve_snippet=lambda row: f"fresh-{row['id']}",
        resolve_ref=lambda ref: None, with_flags=False)
    assert clip["metadata"]["clip"]["src"] == "fresh-s1"
    assert "deck" not in card["metadata"]
    assert "new_coach_feedback" not in page


def test_practice_tries_from_several_practices_are_read_side_by_side(monkeypatch):
    """Each practice is read only once all three are being read: one after
    another, the first would wait for the others and time out."""
    import threading
    from services import lounge_clips
    monkeypatch.setattr(lounge_clips, "_practice_allowed", lambda user_id, database: True)
    together = threading.Barrier(3, timeout=5)

    class _PracticeDb:
        def get_confident_voice_practice(self, pid, owner):
            together.wait()
            return {"id": pid, "owner_user_id": owner}

        def list_confident_voice_practice_attempts(self, pid):
            return [{"id": f"try-{pid}", "audio_ref": f"s3://b/{pid}.webm"}]

    tries = [{"kind": "walk_step", "metadata": {"clip": {
        "practice_id": pid, "attempt_id": f"try-{pid}", "src": "old"}}}
        for pid in ("p1", "p2", "p3")]
    lounge_clips.refresh_practice_clips(tries, "me", _PracticeDb(),
                                        lambda ref: f"signed-{ref}")
    assert [t["metadata"]["clip"]["src"] for t in tries] == [
        "signed-s3://b/p1.webm", "signed-s3://b/p2.webm", "signed-s3://b/p3.webm"]

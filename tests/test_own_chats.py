"""
STORY    As a speaker, I want every chat of my own to be the same kind of chat,
         in one flat list, each holding what I wrote there, so that I decide
         what a chat is by how I use it (founder, N700).
OUTCOME
  O1  A message written in a chat stays in it; a message written before
      N700 is read into its project's chat (by its project, or by its Take),
      else into the chat that carries on its old section.
  O2  Will's unprompted message (no chat, no Take) goes to the chat the
      speaker used last; the speaker's own words and a Take's rows keep
      their place.
  O3  A chat turn sent from one of the speaker's own chats names it and
      makes it the chat used last; a chat that is not theirs names none.
  O4  A page of messages says, row by row, the chat each belongs to; with no
      own chats yet it is left as it was.
PROVES   O1 -> test_a_message_belongs_to_its_chat_and_older_ones_find_theirs
         O2 -> test_will_s_unprompted_message_goes_to_the_chat_used_last
         O3 -> test_a_turn_names_only_the_speaker_s_own_chat
         O4 -> test_a_page_says_each_row_s_chat
"""
from __future__ import annotations

import unittest
from unittest import mock

from services import own_chats

COACH = {"id": "chat-coach", "legacy_place": "speaking", "arc_id": None}
PRINCIPLES = {"id": "chat-principles", "legacy_place": "principles", "arc_id": None}
TALK = {"id": "chat-talk", "legacy_place": None, "arc_id": "arc-1"}
NEW = {"id": "chat-new", "legacy_place": None, "arc_id": None}
CHATS = [COACH, PRINCIPLES, TALK, NEW]


def _row(role="user", kind="text", **meta):
    return {"role": role, "kind": kind, "body": "x", "metadata": meta}


class OwnChats(unittest.TestCase):
    def test_a_message_belongs_to_its_chat_and_older_ones_find_theirs(self):
        of = lambda row, takes=None: own_chats.chat_of_row(row, CHATS, takes)  # noqa: E731
        self.assertEqual(of(_row(chat_id="chat-new")), "chat-new")
        self.assertIsNone(of(_row(chat_id="someone-elses")))
        self.assertEqual(of(_row(role="bot", kind="walk_step", arc_id="arc-1")), "chat-talk")
        self.assertEqual(of(_row(role="bot", kind="walk_step", take_session_id="take-9"),
                            {"take-9": "arc-1"}), "chat-talk")
        self.assertEqual(of(_row(place="speaking")), "chat-coach")
        self.assertEqual(of(_row(role="bot", offer="sunday_note")), "chat-coach")

    def test_will_s_unprompted_message_goes_to_the_chat_used_last(self):
        rows = [
            _row(role="bot", kind="text", offer="your_why_ask"),
            _row(role="user", kind="text"),
            _row(role="bot", kind="walk_step", take_session_id="take-9"),
            _row(role="bot", kind="text", chat_id="chat-talk"),
        ]
        with mock.patch.object(own_chats, "last_used", lambda _db, _user: "chat-new"):
            out = own_chats.stamp_unplaced(object(), "user-1", rows)
        self.assertEqual(out[0]["metadata"]["chat_id"], "chat-new")
        self.assertNotIn("chat_id", out[1]["metadata"])
        self.assertNotIn("chat_id", out[2]["metadata"])
        self.assertEqual(out[3]["metadata"]["chat_id"], "chat-talk")
        with mock.patch.object(own_chats, "last_used", lambda _db, _user: None):
            self.assertEqual(own_chats.stamp_unplaced(object(), "user-1", rows[:1]), rows[:1])

    def test_a_turn_names_only_the_speaker_s_own_chat(self):
        from routes.v2 import coaching

        touched = []
        owned = {("user-1", "chat-new"): NEW, ("user-1", "archived"): {"id": "archived", "archived_at": "now"}}
        with mock.patch.object(own_chats, "owned", lambda _db, user, chat: owned.get((user, chat))), \
                mock.patch.object(own_chats, "touch", lambda _db, user, chat: touched.append(chat)):
            self.assertEqual(coaching._own_chat_scope({"own_chat": "chat-new"}, "user-1"), {"chat_id": "chat-new"})
            self.assertEqual(coaching._own_chat_scope({"own_chat": "chat-other"}, "user-1"), {})
            self.assertEqual(coaching._own_chat_scope({"own_chat": "archived"}, "user-1"), {})
            self.assertEqual(coaching._own_chat_scope({"own_chat": None}, "user-1"), {})
        self.assertEqual(touched, ["chat-new"])
        self.assertEqual(coaching._with_own_chat({"arc_id": "arc-1"}, {"chat_id": "c"}),
                         {"arc_id": "arc-1", "chat_id": "c"})
        self.assertIsNone(coaching._with_own_chat(None, {}))

    def test_a_page_says_each_row_s_chat(self):
        page = [_row(chat_id="chat-new"), _row(role="bot", kind="walk_step", arc_id="arc-1"), _row(place="speaking")]
        own_chats.label_page(page, CHATS)
        self.assertEqual([m["own_chat_id"] for m in page], ["chat-new", "chat-talk", "chat-coach"])
        bare = [_row(place="speaking")]
        own_chats.label_page(bare, [])
        self.assertNotIn("own_chat_id", bare[0])


class ArchivedDeletionTests(unittest.TestCase):
    def test_request_is_scoped_to_the_owner_and_is_idempotent(self):
        database = mock.MagicMock()
        chain = database.client.table.return_value.update.return_value
        chain.eq.return_value = chain
        chain.is_.return_value = chain
        chain.not_.is_.return_value = chain
        chain.execute.return_value.data = []
        original = {"id": "mine", "archived_at": "archive", "deletion_requested_at": "first request"}
        with mock.patch.object(own_chats, "owned", return_value=original) as read:
            self.assertEqual(own_chats.set_deletion_requested(database, "owner", "mine", True), original)
        chain.eq.assert_has_calls([mock.call("user_id", "owner"), mock.call("id", "mine")])
        chain.is_.assert_has_calls([mock.call("arc_id", "null"), mock.call("deletion_requested_at", "null")])
        chain.not_.is_.assert_called_once_with("archived_at", "null")
        read.assert_called_once_with(database, "owner", "mine")

    def test_unrelated_active_or_linked_chats_cannot_enter_the_queue(self):
        database = mock.MagicMock()
        chain = database.client.table.return_value.update.return_value
        chain.eq.return_value = chain
        chain.is_.return_value = chain
        chain.not_.is_.return_value = chain
        chain.execute.return_value.data = []
        for chat in (None, {"id": "active"}, {"archived_at": "archive", "arc_id": "project"}):
            with mock.patch.object(own_chats, "owned", return_value=chat):
                self.assertIsNone(own_chats.set_deletion_requested(database, "owner", "target", True))
        self.assertIsNone(own_chats.set_archived(database, "owner", "target", False))
        chain.is_.assert_called_with("deletion_requested_at", "null")

    def test_project_attachment_cannot_report_success_if_archive_won(self):
        database = mock.MagicMock()
        chain = database.client.table.return_value.update.return_value
        chain.eq.return_value = chain
        chain.is_.return_value = chain
        chain.execute.return_value.data = []
        active = {"id": "mine"}
        archived = {**active, "archived_at": "archive", "deletion_requested_at": "request"}
        linked = {**active, "arc_id": "project"}
        with mock.patch.object(own_chats, "owned", side_effect=[active, archived, active, linked]):
            self.assertIsNone(own_chats.attach_project(database, "owner", "mine", "project"))
            self.assertEqual(own_chats.attach_project(database, "owner", "mine", "project"), linked)
        chain.is_.assert_any_call("archived_at", "null")

    def test_the_signed_in_chat_request_and_cancellation_use_the_same_route(self):
        from flask import Flask

        from routes.v2 import own_chats as routes

        app = Flask(__name__)
        app.add_url_rule("/chats/<chat_id>", view_func=routes.v2_own_chats_rename, methods=["PATCH"])
        chat_id = "22222222-2222-4222-8222-222222222222"
        path = f"/chats/{chat_id}"
        client = app.test_client()
        assert client.patch(path, json={"deletion_requested": True}).status_code == 401
        with mock.patch("auth.verify_supabase_token", return_value={"sub": "owner"}), \
                mock.patch.object(own_chats, "set_deletion_requested") as change:
            for requested in (True, False):
                change.return_value = {"id": chat_id, "archived_at": "archive",
                                       "deletion_requested_at": "request" if requested else None}
                result = client.patch(path, headers={"Authorization": "Bearer test"},
                                      json={"deletion_requested": requested})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.get_json()["chat"]["deletion_requested"], requested)
                change.assert_called_with(routes.db, "owner", chat_id, requested)


if __name__ == "__main__":
    unittest.main()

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
  O5  The retired section neither opens nor receives automatic replies.
      Other conversations, including renamed and project chats, remain.
      Existing records retain their original private chat IDs.
PROVES   O5 -> test_retired_section_keeps_history_without_opening_a_new_chat
               test_retired_cards_stay_in_records_and_out_of_model_history
         O1 -> test_a_message_belongs_to_its_chat_and_older_ones_find_theirs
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
    def test_retired_section_keeps_history_without_opening_a_new_chat(self):
        from flask import Flask

        import auth
        from routes.v2 import register_domains
        from routes.v2.blueprint import v2_bp
        from services.db import db

        register_domains()
        app = Flask(__name__)
        app.register_blueprint(v2_bp, url_prefix="/v2")
        client = app.test_client()
        hidden = {**PRINCIPLES, "title": "Principles"}
        other = {**NEW, "title": "Principles"}
        headers = {"Authorization": "Bearer t"}
        chats = [hidden, other, COACH]
        with mock.patch.object(auth, "verify_supabase_token", lambda _t: {"sub": "u1"}), \
                mock.patch.object(own_chats, "_projects", return_value=[]), \
                mock.patch.object(own_chats, "_read", return_value=chats), \
                mock.patch.object(own_chats, "_insert", return_value=None) as insert, \
                mock.patch.object(db, "get_lounge_messages_page", return_value=[_row(offer="life_goals")]):
            def owner_list():
                result = client.get("/v2/user/own-chats", headers=headers)
                self.assertEqual(result.status_code, 200)
                return result.get_json()

            def visible():
                return [row["id"] for row in owner_list()["chats"]]

            self.assertEqual(client.get("/v2/user/own-chats").status_code, 401)
            self.assertEqual(visible(), ["chat-new", "chat-coach"])
            old_send = {"place": "principles", "question": "Can I write here?", "persist": True}
            with mock.patch("routes.v2.coaching.claim_chat_turn") as claim, \
                    mock.patch("routes.v2.coaching.answer_chat") as answer:
                self.assertEqual(client.post("/v2/chat/query", headers=headers, json=old_send).status_code, 404)
                self.assertEqual(client.post("/v2/chat/query", headers=headers, data=old_send,
                                             content_type="multipart/form-data").status_code, 404)
                chats.remove(hidden)
                self.assertEqual(client.post("/v2/chat/query", headers=headers, json=old_send).status_code, 404)
                chats.insert(0, hidden)
                claim.assert_not_called()
                answer.assert_not_called()
            original = owner_list()["retired"]
            self.assertEqual([r["id"] for r in original], [hidden["id"]])
            self.assertFalse(original[0]["archived"])
            self.assertFalse(original[0]["deletion_requested"])
            hidden.update(archived_at="then", deletion_requested_at="now")
            self.assertIn(hidden["id"], visible())  # older clients' archive
            self.assertTrue(owner_list()["retired"][0]["deletion_requested"])
            hidden.update(deletion_requested_at=None, archived_at=None)
            self.assertEqual(owner_list()["retired"], original)
            self.assertNotIn(hidden["id"], visible())
            self.assertEqual(own_chats.chat_of_row(_row(offer="life_goals"), chats), hidden["id"])
            from routes.v2.coaching import _own_chat_scope

            hidden["title"] = "My book"
            self.assertEqual(_own_chat_scope(old_send, "u1", touch=False), {"chat_id": hidden["id"]})
            self.assertIn(hidden["id"], visible())
            self.assertEqual(owner_list()["retired"], [])
            hidden.update(title="Principles", arc_id="project")
            self.assertEqual(_own_chat_scope(old_send, "u1", touch=False), {"chat_id": hidden["id"]})
            self.assertIn(hidden["id"], visible())
            chats.clear()
            visible()
            # A pre-N700 record receives a stable owner ID for deletion, never a new active chat.
            created = [call.args[1] for call in insert.call_args_list]
            self.assertEqual([row["legacy_place"] for row in created], ["principles", "speaking"])
            self.assertTrue(own_chats.retired_section(created[0]))
            self.assertEqual(created[0]["user_id"], "u1")
            insert.reset_mock()
            with mock.patch.object(db, "get_lounge_messages_page", return_value=[]):
                visible()
                self.assertEqual([call.args[1]["legacy_place"] for call in insert.call_args_list], ["speaking"])

        # The next automatic message belongs to the last usable chat.
        with mock.patch.object(own_chats, "_rows", return_value=[PRINCIPLES, COACH]):
            self.assertEqual(own_chats.last_used(mock.MagicMock(), "u1"), "chat-coach")

    def test_retired_cards_stay_in_records_and_out_of_model_history(self):
        from services import chat_practice, chat_query, project_chat

        marks = [{"life_goal": {"id": "p"}}, {"sunday_note_id": "s"},
                 {"intent": "life_panel"}, {"offer": "life_goals_quarter"}]
        private = [{**_row(role="bot", **meta), "body": "private"} for meta in marks]
        regular = {**_row(role="bot", place="speaking"), "body": "ordinary"}
        database = mock.MagicMock()
        database.get_lounge_messages_page.return_value = [
            regular, _row(chat_id="chat-principles"), _row(place="principles"), *private]
        expected = [{"role": "assistant", "content": "ordinary"}]
        self.assertEqual(chat_query.thread_history(database, "u1", "next?"), expected)
        screen = [{"role": "assistant", "content": "private", "meta": meta} for meta in marks]
        self.assertEqual(chat_query.screen_history([*screen, *expected]), expected)
        database.get_lounge_messages_page.return_value = private
        self.assertEqual(chat_query._conversation_history(
            database, "u1", "next?", [*screen, *expected], None, None, False), expected)
        project = [{**row, "metadata": {**row["metadata"], "project_chat": True}}
                   for row in [regular, *private]]
        self.assertEqual(project_chat._project_history(project), expected)

        for row in [regular, *private]:
            row["metadata"].update(chat_id="chat-new", place="speaking")
        database.get_lounge_messages_page.return_value = [regular, *private]
        with mock.patch.object(own_chats, "read_chats", return_value=CHATS):
            self.assertEqual(chat_query.thread_history(database, "u1", "next?", own_chat_id="chat-new"), expected)
            self.assertEqual(chat_practice.speaking_rows(database, "u1", own_chat_id="chat-new"), [regular])
        self.assertTrue(all(row["body"] == "private" for row in private))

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
        owned["user-1", "retired"] = PRINCIPLES
        with mock.patch.object(own_chats, "owned", lambda _db, user, chat: owned.get((user, chat))), \
                mock.patch.object(own_chats, "touch", lambda _db, user, chat: touched.append(chat)):
            self.assertEqual(coaching._own_chat_scope({"own_chat": "chat-new"}, "user-1"), {"chat_id": "chat-new"})
            self.assertEqual(coaching._own_chat_scope({"own_chat": "chat-other"}, "user-1"), {})
            self.assertEqual(coaching._own_chat_scope({"own_chat": "archived"}, "user-1"), {})
            self.assertEqual(coaching._own_chat_scope({"own_chat": "retired"}, "user-1"), {})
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

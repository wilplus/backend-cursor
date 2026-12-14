"""STORY A member finds an older visible message in its original conversation."""
from types import SimpleNamespace
from uuid import UUID

import pytest

from config import Config
from services import chat_message_search as search
from services.lounge_messages import Rooms


def identifier(index):
    return str(UUID(int=index))


def member(index, **meta):
    return {"source": 1, "message_id": identifier(index), "sent_at": "2026-12-01T10:00:00+00:00",
            "thread_id": identifier(600), "member_id": "mine", "author_id": "theirs", "kind": "text",
            "words": f"message {index}", "meta": meta, "blocked_spans": []}


class Candidates:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.client = self

    def rpc(self, name, args):
        assert name == "search_chat_candidates"
        self.calls.append(args)
        start = next((i + 1 for i, r in enumerate(self.rows) if r["message_id"] == args["p_id"]), 0)
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.rows[start:start + args["p_limit"]]))


def test_private_matches_do_not_create_empty_pages_or_disclose_their_existence(monkeypatch):
    monkeypatch.setattr(Config, "SUPABASE_SERVICE_ROLE_KEY", "synthetic-test-secret")
    blocked = [member(i, held_until="2099-12-01T00:00:00+00:00") for i in range(1, 42)]
    assert search.search(Candidates(blocked), "user", "message") == {"hits": [], "next_cursor": None}
    db = Candidates([*blocked, *(member(i) for i in range(50, 78))])
    first = search.search(db, "user", "message")
    assert len(first["hits"]) == 25 and first["hits"][0]["id"] == identifier(50)
    assert all(c["p_limit"] <= 26 and c["p_user"] == "user" for c in db.calls)
    second = search.search(db, "user", "message", first["next_cursor"])
    assert [r["id"] for r in second["hits"]] == [identifier(i) for i in (75, 76, 77)]
    assert second["next_cursor"] is None
    for other, term in [("someone-else", "message"), ("user", "different")]:
        with pytest.raises(ValueError):
            search.search(db, other, term, first["next_cursor"])


def test_old_take_routes_to_its_project_and_archived_chats_are_excluded(monkeypatch):
    from services import chat_structure
    from services.project_deletion import ProjectDeletionService
    monkeypatch.setattr(search, "host_rooms", lambda *_: Rooms())
    monkeypatch.setattr(chat_structure, "read", lambda *_: (1, {"coach": "active"}))
    monkeypatch.setattr(ProjectDeletionService, "archived_projects", lambda *_: {"gone"})
    monkeypatch.setattr(ProjectDeletionService, "erased_projects", lambda *_: set())
    monkeypatch.setattr(search.own_chats, "read_chats", lambda *_: [
        {"id": "home", "legacy_place": "speaking"}, {"id": "project", "arc_id": "arc"},
        {"id": "retired", "legacy_place": "principles", "title": "Principles"},
        {"id": "old", "arc_id": "gone"}, {"id": "hidden", "archived_at": "yesterday"},
    ])
    monkeypatch.setattr(search.own_chats, "take_projects", lambda *_: {"take": "arc"})
    rows = [{**member(i), "source": 0, "meta": meta} for i, meta in enumerate([
        {"take_session_id": "take"}, {"chat_id": "old"}, {"chat_id": "hidden"}, {"chat_id": "foreign"},
        {"chat_id": "retired"}, {"offer": "sunday_note"}, {"chat_id": "project", "intent": "life_goals"},
        {"chat_id": "project", "intent": "life_panel"}, {"chat_id": "project"}], 1)]
    result = search.search(Candidates(rows), "user", "message")
    assert [(r["chat"], r["id"]) for r in result["hits"]] == [("project", identifier(1)), ("project", identifier(9))]


def test_a_long_recording_returns_the_passage_containing_the_query():
    row = {**member(1), "words": "earlier " * 400 + "Długi przykład" + " later" * 200}
    hit = search.search(Candidates([row]), "user", "długi przykład")["hits"][0]
    assert "Długi przykład" in hit["text"] and len(hit["text"]) <= 182
    assert hit["id"] == identifier(1) and hit["chat"] == row["thread_id"]

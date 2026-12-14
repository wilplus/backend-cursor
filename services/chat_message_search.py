"""Read-only, paginated search across the caller's own and member conversations."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from datetime import datetime
from functools import cached_property
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken

from config import Config

from services import chat_safety, chats, own_chats
from services.lounge_messages import host_rooms, outside_chat_history


def _cipher(user, query):
    # Bind this private continuation to its authenticated reader and search term.
    label = json.dumps(["chat-search-v1", user, query], ensure_ascii=False).encode()
    key = hmac.new(Config.SUPABASE_SERVICE_ROLE_KEY.encode(), label, hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _cursor(value, user, query):
    if not value:
        return None, None, None
    try:
        if not isinstance(value, str) or len(value) > 1024:
            raise ValueError
        stamp, source, identifier = json.loads(_cipher(user, query).decrypt(value.encode()))
        time = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if time.tzinfo is None or source not in (0, 1):
            raise ValueError
        return time.isoformat(), source, str(UUID(identifier))
    except (ValueError, InvalidToken, TypeError, AttributeError) as exc:
        raise ValueError("Invalid search cursor.") from exc


class _Reader:
    def __init__(self, database, user):
        self.database = database
        self.user = user

    @cached_property
    def rooms(self):
        return host_rooms(self.database, self.user)

    @cached_property
    def own(self):
        return own_chats.read_chats(self.database, self.user)

    @cached_property
    def active(self):
        from services import chat_structure
        from services.project_deletion import ProjectDeletionService

        own = [c for c in self.own if not c.get("archived_at")
               and not c.get("deletion_requested_at") and not own_chats.retired_section(c)]
        arcs = {str(c["arc_id"]) for c in own if c.get("arc_id")}
        unavailable = set()
        if arcs:
            projects = ProjectDeletionService(self.database)
            unavailable = projects.archived_projects(arcs) | projects.erased_projects(arcs)
        coach = True
        if any(c.get("legacy_place") == "speaking" for c in own):
            _, layout = chat_structure.read(self.database, self.user)
            coach = layout.get("coach", "active") == "active"
        return {str(c["id"]) for c in own if str(c.get("arc_id")) not in unavailable
                and (coach or c.get("legacy_place") != "speaking")}

    @cached_property
    def take_arcs(self):
        return own_chats.take_projects(self.database, self.user)

    def thread(self, row):
        meta = row.get("meta") or {}
        if row["source"] == 0:
            message = {"kind": row["kind"], "metadata": meta}
            hosted = self.rooms.chat_of(message)
            if hosted:
                return hosted
            if outside_chat_history(meta, scoped=True):
                return None
            legacy_take = not (meta.get("chat_id") or meta.get("arc_id")) and (meta.get("take_session_id") or meta.get("session_id"))
            own = own_chats.chat_of_row(message, self.own, self.take_arcs if legacy_take else {})
            return own if own in self.active else None
        me = str(row["member_id"])
        message = {"kind": row["kind"], "meta": meta, "created_at": row["sent_at"], "author_member_id": row["author_id"]}
        unheard = chat_safety.unheard(me, row["blocked_spans"] or [])
        return str(row["thread_id"]) if chats.visible_to_member(message, me, unheard) else None


def _excerpt(words, query):
    """Keep the match visible and bound the response even for a long voice transcript."""
    if len(words) <= 180:
        return words
    match = re.search(re.escape(query), words, re.IGNORECASE)
    start = max(0, (match.start() if match else 0) - 48)
    end = max(start + 180, match.end() + 48 if match else 180)
    return ("…" if start else "") + words[start:end] + ("…" if end < len(words) else "")


def _position(row):
    return row["sent_at"], row["source"], str(row["message_id"])


def search(database, user, query, cursor=None):
    query = query.strip() if isinstance(query, str) else ""
    if not 1 <= len(query) <= 200:
        raise ValueError("Search needs 1 to 200 characters.")
    position = _cursor(cursor, user, query)
    reader = _Reader(database, user)
    members = chats.enabled(database, user)
    hits = []
    size = 25
    batch_size = size + 1
    last_visible = None
    while True:
        stamp, source, identifier = position
        rows = database.client.rpc("search_chat_candidates", {
            "p_user": user, "p_members": members, "p_query": query, "p_before": stamp, "p_source": source,
            "p_id": identifier, "p_limit": batch_size,
        }).execute().data or []
        for row in rows:
            chat = reader.thread(row)
            if not chat:
                continue
            if len(hits) == size:
                token = _cipher(user, query).encrypt(json.dumps(last_visible).encode()).decode()
                return {"hits": hits, "next_cursor": token}
            hits.append({"id": str(row["message_id"]), "chat": chat, "text": _excerpt(row["words"], query), "lounge": row["source"] == 0})
            last_visible = _position(row)
        if len(rows) < batch_size:
            return {"hits": hits, "next_cursor": None}
        position = _position(rows[-1])


def focused_lounge_message(database, user, thread, identifier):
    """Retrieve a real older row with the same account, thread and visibility checks as search."""
    from services.lounge_messages import place_of
    reader = _Reader(database, user)
    rows = (database.client.table("lounge_messages").select("id,client_id,role,kind,body,metadata,client_created_at")
            .eq("user_id", user).eq("client_id", identifier).eq("chat_erased", False)
            .in_("kind", ["text", "joke", "cadence"]).limit(1).execute().data or [])
    if not rows:
        return []
    row = rows[0]
    if reader.thread({"source": 0, "kind": row["kind"], "meta": row["metadata"]}) != thread:
        return []
    hosted = reader.rooms.chat_of(row)
    if hosted:
        return [{**row, "place": "chat", "chat_id": hosted}]
    return [{**row, "place": place_of(row), "own_chat_id": thread}]

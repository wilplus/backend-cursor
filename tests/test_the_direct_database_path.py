"""
STORY    As the founder, I want the backend to reach the database directly
         when DB_TRANSPORT=postgres, falling back to Supabase's API only when
         it must, so that the API's logs and egress stop counting against the
         Free plan without a speaker or coach noticing (N787).
OUTCOME
  O1  The switch decides the path: off (the default), or on without a
      connection string, the app keeps the REST client; on, table() and rpc()
      go direct and storage and sign-in stay on REST. A client made for a
      sign-in is always REST. A session-pooler DATABASE_URL is moved to the
      transaction pooler's port; a direct database address is not used.
  O2  A call the direct path cannot make exactly is sent through the REST
      client unchanged, and its answer is the caller's.
  O3  While the pooler cannot be reached, calls go through the REST client;
      the pooler is not tried again on every call.
  O4  An update or delete without a filter is refused before any connection
      is opened.
  O5  On the direct path nothing is sent to keep connections warm: the web
      worker and a Take's job open their connections once.
PROVES   O1 -> test_the_switch_decides_the_path
         O2 -> test_a_call_it_cannot_make_goes_through_rest_unchanged
         O3 -> test_an_unreachable_pooler_sends_calls_through_rest
         O4 -> test_an_unfiltered_update_or_delete_is_refused_before_connecting
         O5 -> test_the_direct_path_sends_no_keep_warm_pings
WHY      N787 (11 December 2026): Supabase's API logged every request, the
         keep-warm pings among them, and the project was four times over the
         Free plan's log quota. The answers themselves are compared with
         PostgREST's in tests/test_the_direct_path_answers_as_postgrest_postgres.py.
"""
from __future__ import annotations

import threading
from typing import Any

import psycopg2
import pytest
from postgrest.exceptions import APIError

from services import db_postgres, warm_connections

POOLER = "postgresql://app.ref:secret@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"


class _Rest:
    """A REST client that records the chain it is given."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.storage = object()
        self.auth = object()

    def table(self, name: str) -> "_Chain":
        self.calls.append(("table", (name,), {}))
        return _Chain(self)

    def rpc(self, fn: str, params: Any = None, **kwargs: Any) -> "_Chain":
        self.calls.append(("rpc", (fn, params), kwargs))
        return _Chain(self)


class _Chain:
    def __init__(self, rest: _Rest) -> None:
        self._rest = rest

    def __getattr__(self, name: str) -> Any:
        if name == "not_":
            self._rest.calls.append(("not_", (), {}))
            return self

        def call(*args: Any, **kwargs: Any) -> "_Chain":
            self._rest.calls.append((name, args, kwargs))
            return self
        return call

    def execute(self) -> str:
        return "the REST answer"


@pytest.fixture
def direct(monkeypatch: pytest.MonkeyPatch) -> list:
    """The switch on, a fresh process state, and every connection attempt
    recorded and refused (nothing here may reach a database)."""
    monkeypatch.setenv("DB_TRANSPORT", "postgres")
    monkeypatch.setenv("DATABASE_POOLER_URL", POOLER)
    monkeypatch.setattr(db_postgres, "_pools", {})
    monkeypatch.setattr(db_postgres, "_broken_until", {})
    monkeypatch.setattr(db_postgres, "_role_refused", set())
    monkeypatch.setattr(db_postgres, "_logged", set())
    attempts: list = []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        attempts.append(args)
        raise psycopg2.OperationalError("could not connect to server: Connection refused")
    monkeypatch.setattr(psycopg2, "connect", refuse)
    return attempts


def test_the_switch_decides_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    rest = _Rest()
    for name in ("DB_TRANSPORT", "DATABASE_POOLER_URL", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(db_postgres, "_logged", set())
    assert db_postgres.wrap(rest) is rest

    monkeypatch.setenv("DB_TRANSPORT", "postgres")
    assert db_postgres.wrap(rest) is rest  # on, but nowhere to connect

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.abcd.supabase.co:5432/postgres")
    assert db_postgres.wrap(rest) is rest  # a direct address is not the pooler

    monkeypatch.setenv("DATABASE_URL", "postgresql://u.ref:p@aws-0-eu.pooler.supabase.com:5432/postgres")
    assert db_postgres.pooler_url() == "postgresql://u.ref:p@aws-0-eu.pooler.supabase.com:6543/postgres"
    client = db_postgres.wrap(rest)
    assert isinstance(client, db_postgres.PgClient)
    assert client.storage is rest.storage and client.auth is rest.auth

    from services import db as db_module
    monkeypatch.setattr(db_module.db, "_build_rest_client", lambda: rest)
    assert db_module.new_client() is rest


def test_a_call_it_cannot_make_goes_through_rest_unchanged(direct: list) -> None:
    rest = _Rest()
    client = db_postgres.PgClient(rest)

    answer = (client.table("lounge_messages").select("id,author:profiles(name)")
              .eq("chat_id", "c1").not_.is_("erased_at", "null")
              .order("created_at", desc=True).limit(5).execute())

    assert answer == "the REST answer"
    assert rest.calls == [
        ("table", ("lounge_messages",), {}),
        ("select", ("id,author:profiles(name)",), {"count": None, "head": None}),
        ("eq", ("chat_id", "c1"), {}),
        ("not_", (), {}),
        ("is_", ("erased_at", "null"), {}),
        ("order", ("created_at",), {"desc": True, "nullsfirst": None, "foreign_table": None}),
        ("limit", (5,), {"foreign_table": None}),
    ]
    assert direct == []  # decided before any connection

    rest.calls.clear()
    assert client.rpc("count_things", {"a": 1}, count="exact").execute() == "the REST answer"
    assert rest.calls[0] == ("rpc", ("count_things", {"a": 1}), {"count": "exact", "head": False, "get": False})


def test_an_unreachable_pooler_sends_calls_through_rest(direct: list) -> None:
    rest = _Rest()
    client = db_postgres.PgClient(rest)

    assert client.table("takes").select("id").eq("id", "t1").execute() == "the REST answer"
    assert len(direct) == 1
    # A write: nothing was sent to the database, so REST makes it once.
    assert client.table("takes").insert({"id": "t2"}).execute() == "the REST answer"
    assert client.rpc("start_take", {"take_id": "t2"}).execute() == "the REST answer"
    assert len(direct) == 1  # the pooler is left alone for a while
    assert [call[0] for call in rest.calls].count("table") == 2
    assert ("insert", ({"id": "t2"},)) in [call[:2] for call in rest.calls]


def test_an_unfiltered_update_or_delete_is_refused_before_connecting(direct: list) -> None:
    rest = _Rest()
    client = db_postgres.PgClient(rest)
    for call in (lambda: client.table("takes").update({"status": "x"}).execute(),
                 lambda: client.table("takes").delete().execute()):
        with pytest.raises(APIError) as refused:
            call()
        assert refused.value.code == "21000"
    assert direct == [] and rest.calls == []


def test_the_direct_path_sends_no_keep_warm_pings(direct: list,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    pings: list = []
    opened: list = []
    monkeypatch.setattr(warm_connections, "_ping_every_lane", lambda count=None: pings.append(count))
    monkeypatch.setattr(warm_connections, "_warm_signing_keys", lambda: None)
    monkeypatch.setattr(db_postgres, "open_connections", lambda count: opened.append(count) or count)
    monkeypatch.setattr(warm_connections, "_started", False)

    def settle() -> None:
        for thread in threading.enumerate():
            if thread.name.startswith("warm-connections"):
                thread.join(timeout=5)

    warm_connections.start()
    settle()
    with warm_connections.held_warm(4):
        settle()
    assert opened == [warm_connections._web_connections(), 4]
    assert pings == []

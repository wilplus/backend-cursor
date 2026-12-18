"""In-memory chat tables used by the remaining join and membership tests."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

ME = "11111111-1111-4111-8111-111111111111"
SOMEONE = "22222222-2222-4222-8222-222222222222"
#: Signed in, in no chat of ours.
OTHER = "33333333-3333-4333-8333-333333333333"
GATE = "PLF1_PROCESSING_AUTHORIZATION_MODE"


#: The foreign keys an embed follows: (parent table, embedded table) -> the
#: embedded table's column naming the parent's id.
_EMBEDS = {("chat_threads", "chat_messages"): "thread_id"}


class _Query:
    """One PostgREST call on an in-memory table: filters, order, limit, and
    an embedded table ordered and limited per parent row, as PostgREST does
    (``select("...,chat_messages(...)")`` with ``foreign_table=``)."""

    def __init__(self, store: "_Store", name: str):
        self.store, self.name = store, name
        self.filters: list = []
        self.sort: tuple | None = None
        self.cap: int | None = None
        self.write: tuple | None = None
        self.embed: str | None = None
        self.embed_sort: tuple | None = None
        self.embed_cap: int | None = None

    def select(self, columns="*"):
        for (parent, child) in _EMBEDS:
            if parent == self.name and f"{child}(" in str(columns):
                self.embed = child
        return self

    def eq(self, column, value):
        self.filters.append(lambda r: r.get(column) == value)
        return self

    def in_(self, column, values):
        self.filters.append(lambda r: r.get(column) in set(values))
        return self

    def gte(self, column, value):
        self.filters.append(lambda r: r.get(column) is not None and str(r.get(column)) >= str(value))
        return self

    def is_(self, column, value):
        # Only "null", the one IS the services use.
        self.filters.append(lambda r: r.get(column) is None)
        return self

    def order(self, column, desc=False, foreign_table=None):
        if foreign_table:
            self.embed_sort = (column, desc)
        else:
            self.sort = (column, desc)
        return self

    def limit(self, n, foreign_table=None):
        if foreign_table:
            self.embed_cap = n
        else:
            self.cap = n
        return self

    def range(self, start, end):
        # A page of rows, as PostgREST's range (start and end both in).
        self.span = (start, end)
        return self

    def insert(self, payload):
        self.write = ("insert", payload if isinstance(payload, list) else [payload])
        return self

    def delete(self):
        self.write = ("delete", None)
        return self

    def update(self, payload):
        self.write = ("update", payload)
        return self

    def execute(self):
        rows = self.store.tables.setdefault(self.name, [])
        if self.write and self.write[0] == "insert":
            made = [self.store.defaults(self.name, r) for r in self.write[1]]
            rows.extend(made)
            return _Result([dict(r) for r in made])
        hits = [r for r in rows if all(f(r) for f in self.filters)]
        if self.write and self.write[0] == "update":
            for r in hits:
                r.update(self.write[1])
            return _Result([dict(r) for r in hits])
        if self.write:
            self.store.tables[self.name] = [r for r in rows if r not in hits]
            return _Result(hits)
        if self.sort:
            hits.sort(key=lambda r: r[self.sort[0]], reverse=self.sort[1])
        span = getattr(self, "span", None)
        if span:
            hits = hits[span[0]:span[1] + 1]
        out = [dict(r) for r in hits[:self.cap]]
        if self.embed:
            key = _EMBEDS[(self.name, self.embed)]
            children = self.store.tables.get(self.embed, [])
            for row in out:
                mine = [dict(c) for c in children if c.get(key) == row.get("id")]
                if self.embed_sort:
                    mine.sort(key=lambda c: c[self.embed_sort[0]], reverse=self.embed_sort[1])
                row[self.embed] = mine[:self.embed_cap]
        self.store.reads.append(self.name)
        return _Result(out)


class _Result:
    def __init__(self, rows):
        self.data = rows


class _Store:
    """The three chat tables in memory, standing in for db.client."""

    def __init__(self):
        self.tables: dict[str, list[dict]] = {}
        self.clock = datetime.now(timezone.utc)
        self.reads: list[str] = []  # the tables read, one entry a read

    def table(self, name):
        return _Query(self, name)

    def defaults(self, name, row):
        self.clock += timedelta(minutes=1)
        made = {"id": str(uuid.uuid4()), "created_at": self.clock.isoformat(), **row}
        if name == "chat_messages":
            made.setdefault("meta", {})
        return made

    def count(self, name):
        return len(self.tables.get(name, []))



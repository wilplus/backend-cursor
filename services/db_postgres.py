"""The direct database path (N787): ``table()`` and ``rpc()`` over Postgres,
through Supabase's transaction pooler, instead of the REST API (PostgREST).

Why. Supabase's API writes a log line for every request and counts every
reply as egress; on 10 December 2026 the project was four times over the
Free plan's log ingestion. Queries over a direct connection are not logged
one by one, and a direct connection needs no keep-alive pings
(services/warm_connections.py).

What stays the same. Callers keep writing ``db.client.table(...)...execute()``
and get the same ``data``, ``count`` and ``APIError`` codes PostgREST gives:
each call becomes ONE SQL statement that asks Postgres for the JSON PostgREST
would have built (``json_agg`` over the same rows, so a timestamp or a number
reads exactly as before), sent in one round trip, as the service role, in its
own transaction. Like Supabase's API it caps a read at ``DB_MAX_ROWS`` rows
(1000) and refuses an update or delete without a filter.

What goes through the REST API anyway. A call this module cannot make exactly
(a select that embeds another table, a cast it does not know, ``single()``,
an upsert with ``default_to_null=False``) is sent through the REST client
unchanged, and so is every call while the pooler cannot be reached (nothing
was sent yet, so a write cannot run twice). Each such call is logged once per
process ("via REST"), so it can be moved later.

The switch. ``DB_TRANSPORT=postgres`` turns it on; anything else is today's
REST path. The connection string is ``DATABASE_POOLER_URL`` (Supabase's
transaction pooler, port 6543); without it a session-pooler ``DATABASE_URL``
on ``*.pooler.supabase.com`` is used with port 6543 instead. Storage and
sign-in always stay on the REST client.

Forks. The job worker forks a process per job, and gunicorn forks its
workers. A connection belongs to the process that opened it: a child opens
its own and never closes its parent's (closing one would end the parent's
session over the shared socket), so the parent's stay referenced, unused.
"""
from __future__ import annotations

import json
import logging
import os
import re
import select
import threading
import time
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit, urlunsplit

logger = logging.getLogger(__name__)

#: PostgREST's own answer for a read with no limit (Supabase's "Max rows").
DEFAULT_MAX_ROWS = 1000
#: The REST client's timeout; beyond it the caller had already given up.
DEFAULT_STATEMENT_TIMEOUT_MS = 120_000
#: How long a broken pooler is left alone before it is tried again.
BREAKER_S = 30.0
#: How long a call waits for a free connection before it errors.
ACQUIRE_TIMEOUT_S = 30.0
#: Two more tries for a read whose connection dropped: at once, then after a
#: short wait (as services/db_transport resends a read).
_READ_PAUSES_S = (0.0, 0.25)

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_ARROW = re.compile(r"(->>|->)")
_COMPARE = {"eq": "=", "neq": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


class Unsupported(Exception):
    """This call cannot be made exactly here; it goes through the REST API."""


class _NoConnection(Exception):
    """No connection to send on; nothing was sent."""

    def __init__(self, why: str, unreachable: bool = True) -> None:
        super().__init__(why)
        self.unreachable = unreachable


# ── Settings ───────────────────────────────────────────────────────────────

def wanted() -> bool:
    return (os.getenv("DB_TRANSPORT") or "rest").strip().lower() == "postgres"


def pooler_url() -> Optional[str]:
    """``DATABASE_POOLER_URL``, or a session-pooler ``DATABASE_URL`` moved to
    the transaction pooler's port. None when neither is there: a direct
    ``db.<ref>.supabase.co`` address holds a Postgres session per connection,
    which is what the transaction pooler exists to avoid."""
    explicit = (os.getenv("DATABASE_POOLER_URL") or "").strip()
    if explicit:
        return explicit
    base = (os.getenv("DATABASE_URL") or "").strip()
    if not base:
        return None
    try:
        parts = urlsplit(base)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return None
    if not host.endswith(".pooler.supabase.com"):
        return None
    if port == 6543:
        return base
    netloc = parts.netloc.rsplit("@", 1)
    hostport = netloc[-1]
    hostport = hostport.rsplit(":", 1)[0] if ":" in hostport else hostport
    new_netloc = (netloc[0] + "@" if len(netloc) == 2 else "") + f"{hostport}:6543"
    return urlunsplit((parts.scheme, new_netloc, parts.path, parts.query, parts.fragment))


def _env_int(name: str, default: int, floor: int) -> int:
    try:
        return max(floor, int((os.getenv(name) or str(default)).strip()))
    except ValueError:
        return default


def max_rows() -> int:
    """0 means no cap."""
    return _env_int("DB_MAX_ROWS", DEFAULT_MAX_ROWS, 0)


def statement_timeout_ms() -> int:
    return _env_int("DB_STATEMENT_TIMEOUT_MS", DEFAULT_STATEMENT_TIMEOUT_MS, 1000)


def pool_size() -> int:
    from services.db_transport import POOL_SIZE
    return _env_int("DB_PG_POOL_SIZE", POOL_SIZE, 1)


def enabled() -> bool:
    """On, and configured. A wanted switch without a connection string is
    logged once and the REST path stays."""
    if not wanted():
        return False
    if pooler_url():
        return True
    _log_once("no-url", logging.ERROR,
              "db_postgres: DB_TRANSPORT=postgres but no DATABASE_POOLER_URL (or "
              "session-pooler DATABASE_URL); staying on the REST API")
    return False


# ── Logging once per process ───────────────────────────────────────────────

_logged: set[tuple[int, str]] = set()


def _log_once(key: str, level: int, msg: str, *args: Any) -> None:
    marker = (os.getpid(), key)
    if marker in _logged:
        return
    _logged.add(marker)
    logger.log(level, msg, *args)


# ── The pool: one per process ──────────────────────────────────────────────

class _Pool:
    """A small LIFO pool of autocommit connections. LIFO keeps the warm ones
    in use; one that the server closed while idle shows as readable and is
    dropped before it is used."""

    def __init__(self, dsn: str, size: int) -> None:
        self._dsn = dsn
        self._size = size
        self._idle: list[Any] = []
        self._open = 0
        self._cond = threading.Condition()

    def _connect(self) -> Any:
        import psycopg2
        kwargs: dict[str, Any] = dict(
            connect_timeout=5, application_name="willab-backend",
            keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3,
        )
        try:
            parsed = psycopg2.extensions.parse_dsn(self._dsn)
        except psycopg2.ProgrammingError:
            parsed = {}
        host = str(parsed.get("host") or "")
        local = host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")
        if "sslmode" not in parsed and not local:
            kwargs["sslmode"] = "require"  # never the database's words in the clear
        conn = psycopg2.connect(self._dsn, **kwargs)
        conn.autocommit = True
        return conn

    @staticmethod
    def _dead(conn: Any) -> bool:
        if conn.closed:
            return True
        try:
            readable, _, _ = select.select([conn.fileno()], [], [], 0)
        except (OSError, ValueError):
            return True
        # An idle connection has nothing to read; something there is the
        # server saying goodbye.
        return bool(readable)

    def acquire(self) -> Any:
        deadline = time.monotonic() + ACQUIRE_TIMEOUT_S
        with self._cond:
            while True:
                while self._idle:
                    conn = self._idle.pop()
                    if self._dead(conn):
                        self._open -= 1
                        _close_quietly(conn)
                        continue
                    return conn
                if self._open < self._size:
                    self._open += 1
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    raise _NoConnection("no free connection", unreachable=False)
                self._cond.wait(left)
        try:
            return self._connect()
        except Exception as err:
            with self._cond:
                self._open -= 1
                self._cond.notify()
            raise _NoConnection(str(err)) from err

    def release(self, conn: Any, broken: bool = False) -> None:
        with self._cond:
            if broken or conn.closed:
                self._open -= 1
                _close_quietly(conn)
            else:
                self._idle.append(conn)
            self._cond.notify()

    def open_idle(self, count: int) -> int:
        """Open up to ``count`` idle connections now (no query is sent)."""
        opened: list[Any] = []
        try:
            for _ in range(count):
                with self._cond:
                    if self._open >= self._size or len(self._idle) + len(opened) >= count:
                        break
                    self._open += 1
                try:
                    opened.append(self._connect())
                except Exception:
                    with self._cond:
                        self._open -= 1
                    raise
        finally:
            with self._cond:
                self._idle.extend(opened)
                self._cond.notify_all()
        return len(opened)


def _close_quietly(conn: Any) -> None:
    try:
        conn.close()
    except Exception:  # noqa: BLE001 -- it is being thrown away
        pass


_registry_lock = threading.Lock()
_pools: dict[int, _Pool] = {}      # pid -> pool; a parent's stays, unused
_broken_until: dict[int, float] = {}
_role_refused: set[int] = set()


def _reinit_after_fork() -> None:
    global _registry_lock
    _registry_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reinit_after_fork)


def _pool() -> _Pool:
    pid = os.getpid()
    pool = _pools.get(pid)
    if pool is not None:
        return pool
    with _registry_lock:
        pool = _pools.get(pid)
        if pool is None:
            pool = _Pool(pooler_url() or "", pool_size())
            _pools[pid] = pool
        return pool


def available() -> bool:
    if not enabled():
        return False
    pid = os.getpid()
    if pid in _role_refused:
        return False
    return time.monotonic() >= _broken_until.get(pid, 0.0)


def open_connections(count: int) -> int:
    """Open ``count`` connections ahead of a burst (a Take's job, a web
    worker's first requests). Never raises; returns how many opened."""
    if not available() or count <= 0:
        return 0
    try:
        return _pool().open_idle(count)
    except Exception as err:  # noqa: BLE001 -- only colder
        logger.warning("db_postgres: connections not opened ahead (%s)", err)
        return 0


# ── Running one statement ──────────────────────────────────────────────────

def _prelude() -> str:
    # One implicit transaction: the role and settings last for this
    # statement only, as PostgREST's do for one request.
    return ("SET LOCAL ROLE service_role; "
            "SET LOCAL search_path TO public, extensions; "
            f"SET LOCAL statement_timeout = {statement_timeout_ms()}; ")


def _run(sql: str, params: list[Any], *, read: bool, label: str,
         context: "_ErrorContext") -> Optional[tuple]:
    """Run one statement and return its one row (None when it returns none).
    Raises APIError for a database error, _NoConnection when nothing could
    be sent, and httpx.RemoteProtocolError for a connection lost mid-call."""
    from services.request_context import add_db_time, count_db_call, lap
    import psycopg2

    count_db_call()
    started = time.perf_counter()
    try:
        attempt = 0
        while True:
            pool = _pool()
            try:
                conn = pool.acquire()
            except _NoConnection as err:
                if err.unreachable:
                    _broken_until[os.getpid()] = time.monotonic() + BREAKER_S
                    _log_once(f"down-{int(time.monotonic() // 60)}", logging.ERROR,
                              "db_postgres: the pooler cannot be reached (%s); REST API for %ds",
                              " ".join(str(err).split())[:200], int(BREAKER_S))
                else:
                    _log_once(f"full-{int(time.monotonic() // 60)}", logging.WARNING,
                              "db_postgres: every connection busy for %ds; this call via REST",
                              int(ACQUIRE_TIMEOUT_S))
                raise
            try:
                with lap(label), conn.cursor() as cur:
                    cur.execute(_prelude() + sql, params)
                    row = cur.fetchone() if cur.description else None
            except psycopg2.Error as err:
                if err.pgcode is None:
                    # The connection itself failed. A read is sent again on
                    # a fresh one; a write is never resent.
                    pool.release(conn, broken=True)
                    if read and attempt < len(_READ_PAUSES_S):
                        logger.warning("db_postgres: %s dropped (%s), resending (try %d)",
                                       label, " ".join(str(err).split())[:200], attempt + 2)
                        time.sleep(_READ_PAUSES_S[attempt])
                        attempt += 1
                        continue
                    # Raised as the REST client raises a dropped connection
                    # ("Server disconnected"), so every caller that already
                    # handles one (resending, or giving up) does the same.
                    import httpx
                    raise httpx.RemoteProtocolError(
                        "Server disconnected: the database connection was lost ("
                        + " ".join(str(err).split())[:200] + ")") from err
                pool.release(conn)
                if err.pgcode == "42501" and "to set role" in str(err):
                    _role_refused.add(os.getpid())
                    _log_once("role", logging.ERROR,
                              "db_postgres: the pooler's user cannot act as service_role "
                              "(GRANT service_role TO postgres); staying on the REST API")
                    raise _NoConnection("service_role refused") from err
                raise context.api_error(err) from err
            except BaseException:
                pool.release(conn, broken=True)
                raise
            pool.release(conn)
            return row
    finally:
        add_db_time((time.perf_counter() - started) * 1000)


# ── Errors, as PostgREST words them ────────────────────────────────────────

class _ErrorContext:
    def __init__(self, table: Optional[str] = None, payload_columns: Iterable[str] = ()) -> None:
        self.table = table
        self.payload_columns = list(payload_columns)

    def api_error(self, err: Any) -> Exception:
        from postgrest.exceptions import APIError
        diag = getattr(err, "diag", None)
        code = err.pgcode
        message = (getattr(diag, "message_primary", None) or str(err)).strip()
        details = getattr(diag, "message_detail", None)
        hint = getattr(diag, "message_hint", None)
        if code == "42P01" and self.table and message == f'relation "public.{self.table}" does not exist':
            # PostgREST 13 and later answer a missing table from their schema
            # cache, whatever the verb.
            return APIError({
                "code": "PGRST205", "details": None, "hint": None,
                "message": f"Could not find the table 'public.{self.table}' in the schema cache",
            })
        if code == "42703" and self.table:
            # A write's unknown column: PostgREST answers from its schema cache.
            for column in self.payload_columns:
                if (f'column "{column}" of relation' in message
                        or message == f"column _pg_v.{column} does not exist"):
                    return APIError({
                        "code": "PGRST204", "details": None, "hint": None,
                        "message": f"Could not find the '{column}' column of "
                                   f"'{self.table}' in the schema cache",
                    })
        return APIError({"code": code, "message": message, "details": details, "hint": hint})


# ── Parsing PostgREST's little languages ───────────────────────────────────

def _q(name: str) -> str:
    if not isinstance(name, str) or not _IDENT.match(name):
        raise Unsupported(f"name {name!r}")
    return f'"{name}"'


def _split_top(text: str) -> list[str]:
    """Split on commas outside parentheses and double quotes."""
    out: list[str] = []
    depth = 0
    quoted = False
    escaped = False
    current = ""
    for ch in text:
        if quoted:
            current += ch
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
            continue
        if ch == '"':
            quoted = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise Unsupported("unbalanced parentheses")
        elif ch == "," and depth == 0:
            out.append(current)
            current = ""
            continue
        current += ch
    if quoted or depth:
        raise Unsupported("unbalanced filter")
    out.append(current)
    return out


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        return re.sub(r"\\(.)", r"\1", value[1:-1])
    return value


def _field(text: str, prefix: str) -> tuple[str, list[Any], str]:
    """``col`` or ``col->key->>key`` as SQL, its parameters, and the name
    PostgREST gives it in a select (the last key)."""
    if "." in text or '"' in text:
        raise Unsupported(f"field {text!r}")
    parts = _ARROW.split(text)
    column = parts[0]
    sql = prefix + _q(column)
    params: list[Any] = []
    name = column
    for i in range(1, len(parts), 2):
        arrow, key = parts[i], parts[i + 1]
        if not key:
            raise Unsupported(f"field {text!r}")
        if re.fullmatch(r"-?\d+", key):
            sql += f"{arrow}{int(key)}"
        else:
            sql += f"{arrow}%s"
            params.append(key)
        name = key
    return sql, params, name


def _select_list(columns: str, prefix: str) -> tuple[str, list[Any]]:
    if columns in ("", "*"):
        return prefix + "*", []
    items: list[str] = []
    params: list[Any] = []
    for item in _split_top(columns):
        if not item or "(" in item or "!" in item or item.startswith("..."):
            raise Unsupported("select embeds another table")
        cast = None
        if "::" in item:
            item, cast = item.rsplit("::", 1)
            if not _IDENT.match(cast):
                raise Unsupported(f"cast {cast!r}")
        alias = None
        if ":" in item:
            alias, item = item.split(":", 1)
            if not _IDENT.match(alias):
                raise Unsupported(f"alias {alias!r}")
        if item == "*":
            if alias or cast:
                raise Unsupported("aliased star")
            items.append(prefix + "*")
            continue
        sql, field_params, name = _field(item, prefix)
        if cast:
            sql = f"({sql})::{cast}"
        out_name = alias or name
        if '"' in out_name or "%" in out_name:
            raise Unsupported(f"output name {out_name!r}")
        items.append(f'{sql} AS "{out_name}"')
        params.extend(field_params)
    return ", ".join(items), params


def _condition(column: str, op: str, value: Any, negate: bool,
               prefix: str) -> tuple[str, list[Any]]:
    """One PostgREST filter as SQL. Values are text, as PostgREST receives
    them, so Postgres reads each as the column's own type."""
    field_sql, params, _ = _field(column, prefix)
    params = list(params)
    if op in _COMPARE:
        sql = f"{field_sql} {_COMPARE[op]} %s"
        params.append(value)
    elif op in ("like", "ilike"):
        sql = f"{field_sql} {op.upper()} %s"
        params.append(str(value).replace("*", "%"))
    elif op == "is":
        word = str(value).strip().lower()
        if word == "null":
            sql = f"{field_sql} IS NULL"
        elif word in ("true", "false", "unknown"):
            sql = f"{field_sql} IS {word.upper()}"
        else:
            raise Unsupported(f"is.{value}")
    elif op == "in":
        if not value:
            sql = "FALSE"
        else:
            sql = f"{field_sql} IN ({', '.join(['%s'] * len(value))})"
            params.extend(value)
    else:
        raise Unsupported(f"operator {op!r}")
    if negate:
        sql = f"NOT ({sql})"
    return sql, params


def _logic(text: str, prefix: str, negate: bool = False,
           joiner: str = "OR") -> tuple[str, list[Any]]:
    """An ``or=(...)`` tree: ``a.eq.1,and(b.gt.2,c.is.null)``."""
    parts: list[str] = []
    params: list[Any] = []
    for item in _split_top(text):
        sql, item_params = _logic_item(item, prefix)
        parts.append(sql)
        params.extend(item_params)
    if not parts:
        raise Unsupported("empty logic tree")
    sql = "(" + f" {joiner} ".join(parts) + ")"
    if negate:
        sql = f"NOT {sql}"
    return sql, params


def _logic_item(item: str, prefix: str) -> tuple[str, list[Any]]:
    nested = re.fullmatch(r"(not\.)?(and|or)\((.*)\)", item, re.S)
    if nested:
        return _logic(nested.group(3), prefix, bool(nested.group(1)), nested.group(2).upper())
    column, sep, rest = item.partition(".")
    if not sep:
        raise Unsupported(f"filter {item!r}")
    negate = False
    if rest.startswith("not."):
        negate, rest = True, rest[4:]
    op, sep, raw = rest.partition(".")
    if not sep:
        raise Unsupported(f"filter {item!r}")
    if op == "in":
        if not (raw.startswith("(") and raw.endswith(")")):
            raise Unsupported(f"filter {item!r}")
        inner = raw[1:-1]
        values: Any = [_unquote(v) for v in _split_top(inner)] if inner else []
    else:
        values = _unquote(raw)
    return _condition(column, op, values, negate, prefix)


# ── table() ────────────────────────────────────────────────────────────────

def _text(value: Any) -> str:
    """A filter value as postgrest-py writes it into the URL."""
    return f"{value}"


class _TableQuery:
    """Records the chain as postgrest-py builds it, and runs it as one
    statement at ``execute()`` (or through the REST client when it cannot)."""

    def __init__(self, rest: Any, table: str) -> None:
        self._rest = rest
        self._table = table
        self._calls: list[tuple[str, tuple, dict]] = []
        self._why: Optional[str] = None
        self._verb: Optional[str] = None
        self._columns = "*"
        self._count = False
        self._body: Any = None
        self._returning = True
        self._on_conflict = ""
        self._ignore_duplicates = False
        self._filters: list[tuple[str, list[Any]]] = []
        self._order: list[str] = []
        self._order_params: list[Any] = []
        self._limit: Optional[int] = None
        self._offset: Optional[int] = None
        self._negate = False
        # Columns are qualified by the table's own name, as PostgREST does,
        # so an error names them the same way ("column items.x does not exist").
        try:
            self._prefix = _q(table) + "."
        except Unsupported as why:
            self._prefix = '"?".'
            self._why = str(why)

    # The record of the chain, replayed on the REST client when needed.
    def _log(self, name: str, args: tuple = (), kwargs: Optional[dict] = None) -> None:
        self._calls.append((name, args, kwargs or {}))

    def _refuse(self, why: str) -> None:
        if self._why is None:
            self._why = why

    def _start(self, verb: str) -> None:
        if self._verb is not None:
            self._refuse(f"{verb} after {self._verb}")
        self._verb = verb

    def _filter(self, column: str, op: str, value: Any) -> "_TableQuery":
        negate, self._negate = self._negate, False
        if self._verb not in ("select", "update", "delete"):
            self._refuse(f"filter after {self._verb}")
            return self
        try:
            self._filters.append(_condition(column, op, value, negate, self._prefix))
        except Unsupported as why:
            self._refuse(str(why))
        return self

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)

        def recorded(*args: Any, **kwargs: Any) -> "_TableQuery":
            self._log(name, args, kwargs)
            self._refuse(f".{name}()")
            return self
        return recorded

    # Verbs.
    def select(self, *columns: str, count: Any = None, head: Optional[bool] = None) -> "_TableQuery":
        self._log("select", columns, {"count": count, "head": head})
        self._start("select")
        from postgrest.base_request_builder import _cleaned_columns
        self._columns = _cleaned_columns(columns or ("*",))
        if head:
            self._refuse("head")
        if count is not None:
            if str(count) != "exact":
                self._refuse(f"count={count}")
            self._count = True
        return self

    def _write_options(self, count: Any, returning: Any) -> None:
        if count is not None:
            self._refuse("count on a write")
        self._returning = str(returning) != "minimal"

    def insert(self, json: Any, *, count: Any = None, returning: Any = "representation",
               upsert: bool = False, default_to_null: bool = True) -> "_TableQuery":
        self._log("insert", (json,), {"count": count, "returning": returning,
                                      "upsert": upsert, "default_to_null": default_to_null})
        self._start("upsert" if upsert else "insert")
        self._body = json
        self._write_options(count, returning)
        if not default_to_null:
            self._refuse("default_to_null=False")
        return self

    def upsert(self, json: Any, *, count: Any = None, returning: Any = "representation",
               ignore_duplicates: bool = False, on_conflict: str = "",
               default_to_null: bool = True) -> "_TableQuery":
        self._log("upsert", (json,), {"count": count, "returning": returning,
                                      "ignore_duplicates": ignore_duplicates,
                                      "on_conflict": on_conflict,
                                      "default_to_null": default_to_null})
        self._start("upsert")
        self._body = json
        self._write_options(count, returning)
        self._on_conflict = on_conflict or ""
        self._ignore_duplicates = bool(ignore_duplicates)
        if not default_to_null:
            self._refuse("default_to_null=False")
        return self

    def update(self, json: dict, *, count: Any = None, returning: Any = "representation") -> "_TableQuery":
        self._log("update", (json,), {"count": count, "returning": returning})
        self._start("update")
        self._body = json
        self._write_options(count, returning)
        return self

    def delete(self, *, count: Any = None, returning: Any = "representation") -> "_TableQuery":
        self._log("delete", (), {"count": count, "returning": returning})
        self._start("delete")
        self._write_options(count, returning)
        return self

    # Filters.
    @property
    def not_(self) -> "_TableQuery":
        self._log("not_", (), None)
        self._negate = True
        return self

    def eq(self, column: str, value: Any) -> "_TableQuery":
        self._log("eq", (column, value))
        return self._filter(column, "eq", _text(value))

    def neq(self, column: str, value: Any) -> "_TableQuery":
        self._log("neq", (column, value))
        return self._filter(column, "neq", _text(value))

    def gt(self, column: str, value: Any) -> "_TableQuery":
        self._log("gt", (column, value))
        return self._filter(column, "gt", _text(value))

    def gte(self, column: str, value: Any) -> "_TableQuery":
        self._log("gte", (column, value))
        return self._filter(column, "gte", _text(value))

    def lt(self, column: str, value: Any) -> "_TableQuery":
        self._log("lt", (column, value))
        return self._filter(column, "lt", _text(value))

    def lte(self, column: str, value: Any) -> "_TableQuery":
        self._log("lte", (column, value))
        return self._filter(column, "lte", _text(value))

    def is_(self, column: str, value: Any) -> "_TableQuery":
        self._log("is_", (column, value))
        return self._filter(column, "is", "null" if value is None else _text(value))

    def like(self, column: str, pattern: str) -> "_TableQuery":
        self._log("like", (column, pattern))
        return self._filter(column, "like", _text(pattern))

    def ilike(self, column: str, pattern: str) -> "_TableQuery":
        self._log("ilike", (column, pattern))
        return self._filter(column, "ilike", _text(pattern))

    def in_(self, column: str, values: Iterable[Any]) -> "_TableQuery":
        values = list(values)  # an iterator is read once, here, as postgrest-py does
        self._log("in_", (column, values))
        return self._filter(column, "in", [_text(v) for v in values])

    def match(self, query: dict) -> "_TableQuery":
        if not query:
            raise ValueError("query dictionary should contain at least one key-value pair")
        self._log("match", (dict(query),))
        for key, value in query.items():
            self._filter(key, "eq", _text(value))
        return self

    def or_(self, filters: str, reference_table: Optional[str] = None) -> "_TableQuery":
        self._log("or_", (filters,), {"reference_table": reference_table})
        if reference_table:
            self._refuse("or_ on a referenced table")
        elif self._verb not in ("select", "update", "delete"):
            self._refuse(f"or_ after {self._verb}")
        else:
            try:
                self._filters.append(_logic(str(filters), self._prefix))
            except Unsupported as why:
                self._refuse(str(why))
        return self

    # Shape.
    def order(self, column: str, *, desc: bool = False, nullsfirst: Optional[bool] = None,
              foreign_table: Optional[str] = None) -> "_TableQuery":
        self._log("order", (column,), {"desc": desc, "nullsfirst": nullsfirst,
                                       "foreign_table": foreign_table})
        if foreign_table:
            self._refuse("order on a referenced table")
            return self
        if self._verb != "select":
            self._refuse(f"order after {self._verb}")
            return self
        try:
            sql, params, _ = _field(column, self._prefix)
        except Unsupported as why:
            self._refuse(str(why))
            return self
        sql += " DESC" if desc else " ASC"
        if nullsfirst is not None:
            sql += " NULLS FIRST" if nullsfirst else " NULLS LAST"
        self._order.append(sql)
        self._order_params.extend(params)
        return self

    def _set_window(self, limit: Any = None, offset: Any = None) -> None:
        if self._verb != "select":
            self._refuse(f"limit after {self._verb}")
            return
        try:
            if limit is not None:
                if self._limit is not None:
                    self._refuse("two limits")
                self._limit = int(limit)
                if self._limit < 0:
                    self._refuse("negative limit")
            if offset is not None:
                if self._offset is not None:
                    self._refuse("two offsets")
                self._offset = int(offset)
                if self._offset < 0:
                    self._refuse("negative offset")
        except (TypeError, ValueError):
            self._refuse("limit is not a number")

    def limit(self, size: int, *, foreign_table: Optional[str] = None) -> "_TableQuery":
        self._log("limit", (size,), {"foreign_table": foreign_table})
        if foreign_table:
            self._refuse("limit on a referenced table")
        else:
            self._set_window(limit=size)
        return self

    def offset(self, size: int) -> "_TableQuery":
        self._log("offset", (size,))
        self._set_window(offset=size)
        return self

    def range(self, start: int, end: int, foreign_table: Optional[str] = None) -> "_TableQuery":
        self._log("range", (start, end), {"foreign_table": foreign_table})
        if foreign_table:
            self._refuse("range on a referenced table")
        else:
            self._set_window(limit=end - start + 1, offset=start)
        return self

    # Running.
    def _replay(self) -> Any:
        builder: Any = self._rest.table(self._table)
        for name, args, kwargs in self._calls:
            attr = getattr(builder, name)
            builder = attr if name == "not_" else attr(*args, **kwargs)
        return builder.execute()

    def execute(self) -> Any:
        if not available():
            return self._replay()
        try:
            if self._why:
                raise Unsupported(self._why)
            sql, params, shape, context = self._compile()
        except Unsupported as why:
            _log_once(f"table:{self._table}:{why}", logging.INFO,
                      "db_postgres: %s via REST (%s)", self._table, why)
            return self._replay()
        method = {"select": "GET", "insert": "POST", "upsert": "POST",
                  "update": "PATCH", "delete": "DELETE"}[self._verb or "select"]
        try:
            row = _run(sql, params, read=self._verb == "select",
                       label=f"db:{method} {self._table}", context=context)
        except _NoConnection:
            return self._replay()
        from postgrest.base_request_builder import APIResponse
        if shape == "none":
            return APIResponse[Any](data=[], count=None)
        assert row is not None
        data = json.loads(row[0])
        count = int(row[1]) if shape == "rows+count" else None
        return APIResponse[Any](data=data, count=count)

    def _where(self) -> tuple[str, list[Any]]:
        if not self._filters:
            return "", []
        return (" WHERE " + " AND ".join(sql for sql, _ in self._filters),
                [p for _, ps in self._filters for p in ps])

    def _compile(self) -> tuple[str, list[Any], str, _ErrorContext]:
        table = f"public.{_q(self._table)}"
        verb = self._verb
        if verb is None:
            raise Unsupported("no verb")
        if verb == "select":
            return self._compile_select(table)
        if verb in ("insert", "upsert"):
            return self._compile_insert(table)
        where, where_params = self._where()
        if not where:
            from postgrest.exceptions import APIError
            raise APIError({"code": "21000", "details": None, "hint": None,
                            "message": f"{verb.upper()} requires a WHERE clause"})
        returning = f" RETURNING {self._prefix}*" if self._returning else ""
        if verb == "delete":
            stmt = f"DELETE FROM {table}{where}{returning}"
            stmt_params = where_params
            context = _ErrorContext(self._table)
        else:
            body = self._body
            if not isinstance(body, dict) or not body:
                raise Unsupported("update body")
            columns = [str(c) for c in body]
            sets = ", ".join(f"{_q(c)} = _pg_v.{_q(c)}" for c in columns)
            stmt = (f"UPDATE {table} SET {sets} FROM "
                    f"json_populate_record(NULL::{table}, %s::json) AS _pg_v{where}{returning}")
            stmt_params = [json.dumps(body)] + where_params
            context = _ErrorContext(self._table, columns)
        return self._wrap_write(stmt, stmt_params, context)

    def _wrap_write(self, stmt: str, params: list[Any],
                    context: _ErrorContext) -> tuple[str, list[Any], str, _ErrorContext]:
        if not self._returning:
            return stmt, params, "none", context
        return (f"WITH _pg_w AS ({stmt}) SELECT coalesce(json_agg(_pg_w), '[]')::text FROM _pg_w",
                params, "rows", context)

    def _compile_select(self, table: str) -> tuple[str, list[Any], str, _ErrorContext]:
        columns_sql, column_params = _select_list(self._columns, self._prefix)
        where, where_params = self._where()
        order = (" ORDER BY " + ", ".join(self._order)) if self._order else ""
        cap = max_rows()
        limit = self._limit
        if cap:
            limit = cap if limit is None else min(limit, cap)
        window = ""
        if limit is not None:
            window += f" LIMIT {int(limit)}"
        if self._offset:
            window += f" OFFSET {int(self._offset)}"
        inner = f"SELECT {columns_sql} FROM {table}{where}{order}{window}"
        data = f"SELECT coalesce(json_agg(_pg_r), '[]')::text FROM ({inner}) AS _pg_r"
        params = column_params + where_params + self._order_params
        context = _ErrorContext(self._table)
        if not self._count:
            return data, params, "rows", context
        sql = f"SELECT ({data}), (SELECT count(*) FROM {table}{where})"
        return sql, params + where_params, "rows+count", context

    def _compile_insert(self, table: str) -> tuple[str, list[Any], str, _ErrorContext]:
        body = self._body
        if isinstance(body, dict):
            rows = [body]
            columns = [str(c) for c in body]
        elif isinstance(body, list) and body and all(isinstance(r, dict) for r in body):
            rows = body
            columns = sorted({str(k) for r in body for k in r})
        else:
            raise Unsupported("insert body")
        context = _ErrorContext(self._table, columns)
        if not columns:
            if len(rows) != 1 or self._verb == "upsert":
                raise Unsupported("insert of empty rows")
            return self._wrap_write(f"INSERT INTO {table} DEFAULT VALUES"
                                    + (f" RETURNING {self._prefix}*" if self._returning else ""),
                                    [], context)
        names = ", ".join(_q(c) for c in columns)
        stmt = (f"INSERT INTO {table} ({names}) SELECT {names} FROM "
                f"json_populate_recordset(NULL::{table}, %s::json)")
        if self._verb == "upsert":
            target = [c.strip() for c in self._on_conflict.split(",") if c.strip()]
            if not target:
                target = _primary_key(self._table, context)
            if self._ignore_duplicates:
                stmt += f" ON CONFLICT ({', '.join(_q(c) for c in target)}) DO NOTHING"
            else:
                sets = ", ".join(f"{_q(c)} = EXCLUDED.{_q(c)}" for c in columns)
                stmt += f" ON CONFLICT ({', '.join(_q(c) for c in target)}) DO UPDATE SET {sets}"
        if self._returning:
            stmt += f" RETURNING {self._prefix}*"
        return self._wrap_write(stmt, [json.dumps(rows)], context)


# ── Schema facts, cached per process ───────────────────────────────────────

_primary_keys: dict[str, list[str]] = {}


def _primary_key(table: str, context: _ErrorContext) -> list[str]:
    """The table's primary key, for an upsert that names no conflict target
    (PostgREST's own default)."""
    if table in _primary_keys:
        return _primary_keys[table]
    row = _run(
        "SELECT coalesce(json_agg(a.attname ORDER BY k.ord), '[]')::text "
        "FROM pg_index i "
        "CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) "
        "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum "
        "WHERE i.indisprimary AND i.indrelid = to_regclass(%s)",
        [f'public."{table}"'], read=True, label=f"db:GET pk {table}", context=context)
    columns = json.loads(row[0]) if row else []
    if not columns:
        raise Unsupported(f"no primary key on {table}")
    _primary_keys[table] = columns
    return columns


class _Function:
    def __init__(self, row: dict) -> None:
        self.name: str = row["name"]
        modes = row["modes"] or ["i"] * len(row["types"])
        self.args = [
            (n or "", t, m) for n, t, m in zip(
                (row["names"] or [""] * len(row["types"])), row["types"], modes)
        ]
        self.in_args = [(n, t) for n, t, m in self.args if m in ("i", "b", "v")]
        # OUT, INOUT and TABLE columns: PostgREST answers with objects even
        # for one column ({"only_out": 12}, [{"only_col": 1}]).
        self.out_args = [n for n, _, m in self.args if m in ("o", "b", "t")]
        self.variadic = any(m == "v" for _, _, m in self.args)
        self.n_defaults: int = row["n_defaults"]
        self.returns_set: bool = row["returns_set"]
        self.kind: str = row["kind"]
        required = len(self.in_args) - self.n_defaults
        self.required = {n for n, _ in self.in_args[:required]}
        self.signature = (tuple(self.args), self.n_defaults, self.returns_set, self.kind)

    @property
    def single_json_body(self) -> bool:
        return (len(self.in_args) == 1 and not self.in_args[0][0]
                and self.in_args[0][1] in ("json", "jsonb"))


_FUNCTIONS_SQL = (
    "SELECT coalesce(json_agg(json_build_object("
    "'name', p.proname, 'names', p.proargnames, 'modes', p.proargmodes::text[], "
    "'types', ARRAY(SELECT format_type(t, NULL) FROM unnest(coalesce(p.proallargtypes, "
    "p.proargtypes::oid[])) WITH ORDINALITY AS u(t, i) ORDER BY i), "
    "'n_defaults', p.pronargdefaults, 'returns_set', p.proretset, "
    "'kind', CASE WHEN p.prorettype = 'void'::regtype THEN 'void' "
    "WHEN rt.typtype = 'c' THEN 'composite' "
    "WHEN p.prorettype = 'record'::regtype THEN 'record' ELSE 'scalar' END"
    ")), '[]')::text FROM pg_proc p JOIN pg_type rt ON rt.oid = p.prorettype "
    "WHERE p.pronamespace = 'public'::regnamespace AND p.prokind = 'f'"
)

_functions: dict[str, tuple[float, list[_Function]]] = {}
#: Facts older than this are read again before a failed call is blamed on them.
_FUNCTION_FACTS_FRESH_S = 60.0


def _load_functions(name: Optional[str], context: _ErrorContext) -> None:
    sql = _FUNCTIONS_SQL + (" AND p.proname = %s" if name else "")
    row = _run(sql, [name] if name else [], read=True,
               label=f"db:GET functions {name or '*'}", context=context)
    found: dict[str, list[_Function]] = {}
    for item in json.loads(row[0]) if row else []:
        found.setdefault(item["name"], []).append(_Function(item))
    now = time.monotonic()
    if name:
        _functions[name] = (now, found.get(name, []))
    else:
        _functions.clear()
        for key, overloads in found.items():
            _functions[key] = (now, overloads)


def prewarm() -> None:
    """Read every public function's shape once (a process that forks
    workers, so each child starts with them). Never raises."""
    if not available():
        return
    try:
        _load_functions(None, _ErrorContext())
    except Exception as err:  # noqa: BLE001 -- each child reads its own
        logger.warning("db_postgres: function shapes not read ahead (%s)", err)


def _resolve(name: str, keys: list[str], context: _ErrorContext,
             fresh: bool = False) -> _Function:
    entry = _functions.get(name)
    if entry is None or fresh:
        _load_functions(name, context)
        entry = _functions[name]
    chosen = _choose(entry[1], keys)
    if chosen is None and not fresh and time.monotonic() - entry[0] > 1.0:
        return _resolve(name, keys, context, fresh=True)
    if chosen is None:
        from postgrest.exceptions import APIError
        listed = ", ".join(keys)
        called = f"({listed})" if keys else " without parameters"
        searched = (f"with parameter{'s' if len(keys) > 1 else ''} {listed}"
                    if keys else "without parameters")
        raise APIError({
            "code": "PGRST202", "hint": None,
            "message": f"Could not find the function public.{name}{called} in the schema cache",
            "details": f"Searched for the function public.{name} {searched} or with a single "
                       "unnamed json/jsonb parameter, but no matches were found in the "
                       "schema cache.",
        })
    return chosen


def _choose(overloads: list[_Function], keys: list[str]) -> Optional[_Function]:
    given = set(keys)
    named = [f for f in overloads
             if not f.single_json_body
             and all(n for n, _ in f.in_args)
             and given <= {n for n, _ in f.in_args} and f.required <= given]
    if len(named) == 1:
        return named[0]
    if len(named) > 1:
        exact = [f for f in named if len(f.in_args) == len(given)]
        if len(exact) == 1:
            return exact[0]
        raise Unsupported("overloaded function")
    body = [f for f in overloads if f.single_json_body]
    if len(body) == 1 and given:
        return body[0]
    if overloads and not named and not body and any(not n for f in overloads for n, _ in f.in_args):
        raise Unsupported("unnamed parameters")
    return None


class _RpcQuery:
    def __init__(self, rest: Any, name: str, params: Optional[dict], count: Any,
                 head: bool, get: bool) -> None:
        self._rest = rest
        self._name = name
        self._params = dict(params or {})
        self._kwargs = {"count": count, "head": head, "get": get}
        self._calls: list[tuple[str, tuple, dict]] = []
        self._why: Optional[str] = None
        if count is not None or head or get:
            self._why = "rpc options"

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)

        def recorded(*args: Any, **kwargs: Any) -> "_RpcQuery":
            self._calls.append((name, args, kwargs))
            self._why = self._why or f"rpc .{name}()"
            return self
        return recorded

    @property
    def not_(self) -> "_RpcQuery":
        self._calls.append(("not_", (), {}))
        self._why = self._why or "rpc filter"
        return self

    def _replay(self) -> Any:
        builder: Any = self._rest.rpc(self._name, self._params, **self._kwargs)
        for name, args, kwargs in self._calls:
            attr = getattr(builder, name)
            builder = attr if name == "not_" else attr(*args, **kwargs)
        return builder.execute()

    def execute(self) -> Any:
        if not available():
            return self._replay()
        context = _ErrorContext()
        try:
            if self._why:
                raise Unsupported(self._why)
            _q(self._name)
            keys = [str(k) for k in self._params]
            fn = _resolve(self._name, keys, context)
            data = self._call(fn, keys, context)
        except Unsupported as why:
            _log_once(f"rpc:{self._name}:{why}", logging.INFO,
                      "db_postgres: rpc %s via REST (%s)", self._name, why)
            return self._replay()
        except _NoConnection:
            return self._replay()
        from postgrest.base_request_builder import SingleAPIResponse
        return SingleAPIResponse[Any](data=data, count=None)

    def _call(self, fn: _Function, keys: list[str], context: _ErrorContext) -> Any:
        from postgrest.exceptions import APIError
        try:
            return self._call_once(fn, keys, context)
        except APIError:
            # A function changed since its shape was read: read it again,
            # and only if it changed, call again. The failed call rolled
            # back whole, so nothing runs twice.
            entry = _functions.get(self._name)
            if entry is None or time.monotonic() - entry[0] < _FUNCTION_FACTS_FRESH_S:
                raise
            try:
                again = _resolve(self._name, keys, context, fresh=True)
            except Exception:  # noqa: BLE001 -- the first error is the one to see
                again = None
            if again is None or again.signature == fn.signature:
                raise
            return self._call_once(again, keys, context)

    def _call_once(self, fn: _Function, keys: list[str], context: _ErrorContext) -> Any:
        if fn.variadic:
            raise Unsupported("variadic function")
        name = f"public.{_q(fn.name)}"
        params: list[Any] = []
        if fn.single_json_body:
            source = ""
            call = f"{name}(%s::{fn.in_args[0][1]})"
            params.append(json.dumps(self._params))
        elif keys:
            types = dict(fn.in_args)
            record = ", ".join(f"{_q(k)} {types[k]}" for k in keys)
            source = f"json_to_record(%s::json) AS _pg_a({record}), "
            call = f"{name}(" + ", ".join(f"{_q(k)} := _pg_a.{_q(k)}" for k in keys) + ")"
            params.append(json.dumps(self._params))
        else:
            source = ""
            call = f"{name}()"
        cap = max_rows()
        limit = f" LIMIT {cap}" if cap else ""
        alias = "_pg_r"
        if fn.kind == "scalar" and fn.out_args:
            # One OUT or TABLE column: name it, so the row reads as an object.
            if len(fn.out_args) != 1 or not fn.out_args[0]:
                raise Unsupported("unnamed OUT column")
            alias = f"_pg_r({_q(fn.out_args[0])})"
        if fn.kind == "void":
            sql = f"SELECT NULL::text FROM {source}{call} AS _pg_r"
        elif fn.kind == "record" and not fn.out_args:
            raise Unsupported("function returns record")
        elif fn.kind == "scalar" and not fn.out_args:
            if fn.returns_set:
                sql = (f"SELECT coalesce(json_agg(_pg_s.v), '[]')::text FROM "
                       f"(SELECT _pg_r.v FROM {source}{call} AS _pg_r(v){limit}) AS _pg_s")
            else:
                sql = (f"SELECT coalesce((json_agg(_pg_r.v) -> 0)::text, 'null') "
                       f"FROM {source}{call} AS _pg_r(v)")
        else:
            if fn.returns_set:
                sql = (f"SELECT coalesce(json_agg(_pg_s), '[]')::text FROM "
                       f"(SELECT _pg_r.* FROM {source}{call} AS {alias}{limit}) AS _pg_s")
            else:
                sql = (f"SELECT coalesce((json_agg(_pg_s) -> 0)::text, 'null') FROM "
                       f"(SELECT _pg_r.* FROM {source}{call} AS {alias}) AS _pg_s")
        row = _run(sql, params, read=False, label=f"db:POST {self._name}", context=context)
        if fn.kind == "void":
            return []  # PostgREST answers 204 with no body, read as []
        return json.loads(row[0]) if row else None


# ── The client ─────────────────────────────────────────────────────────────

class PgClient:
    """``table()``, ``from_()`` and ``rpc()`` over Postgres; everything else
    (storage, auth, functions) is the REST client's own."""

    def __init__(self, rest: Any) -> None:
        self._rest = rest

    @property
    def rest(self) -> Any:
        return self._rest

    def table(self, table_name: str) -> _TableQuery:
        return _TableQuery(self._rest, table_name)

    def from_(self, table_name: str) -> _TableQuery:
        return _TableQuery(self._rest, table_name)

    def rpc(self, fn: str, params: Optional[dict] = None, count: Any = None,
            head: bool = False, get: bool = False) -> _RpcQuery:
        return _RpcQuery(self._rest, fn, params, count, head, get)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._rest, name)


def wrap(rest: Any) -> Any:
    """The client the app uses: the direct path when it is on, else REST."""
    if not enabled():
        return rest
    _log_once("on", logging.INFO, "db_postgres: table() and rpc() go to Postgres directly (N787)")
    return PgClient(rest)

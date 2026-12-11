"""
STORY    As the founder, I want the backend's database calls to give the same
         answers when they go straight to Postgres as they gave through
         Supabase's API, so that switching DB_TRANSPORT changes the bill and
         nothing a speaker or coach sees.
OUTCOME
  O1  Every query shape the backend uses (selects with their filters,
      orders, limits and counts; inserts, upserts, updates and deletes; every
      shape of function) returns the rows, counts and error codes PostgREST
      returned on the same data, Supabase's 1000-row cap included.
PROVES   O1 -> test_each_call_answers_as_postgrest
WHY      N787 (11 December 2026): Supabase's API logged every request, and
         the project was four times over the Free plan's log quota. The
         answers in tests/fixtures/direct_database_path_expected.json were
         recorded from PostgREST 14.1, and 13.0.7 gave the same. 12.2.3
         differs only on a missing table, which it reported in older ways.

To record them again, run PostgREST (with ``db-max-rows = 1000``) on a
UTF-8 database built from tests/integration/direct_database_path.sql, as
Supabase's are, and this module on an identical one with DIRECT_DB_RECORD_FROM=<PostgREST URL> and
DIRECT_DB_RECORD_TOKEN=<a service_role JWT>.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any, Callable

import psycopg2
import pytest

DSN = os.environ.get("DIRECT_DB_REHEARSAL_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="disposable direct-database rehearsal only")

HERE = Path(__file__).resolve().parent
SCHEMA = HERE / "integration" / "direct_database_path.sql"
EXPECTED = HERE / "fixtures" / "direct_database_path_expected.json"
RECORD_FROM = os.environ.get("DIRECT_DB_RECORD_FROM", "")

I1 = "00000000-0000-0000-0000-000000000001"
I3 = "00000000-0000-0000-0000-000000000003"
UTC = dt.timezone.utc

# name -> the call, made on either client. Run in this order: the writes
# change the rows the later reads see, the same way on both sides.
CASES: list[tuple[str, Callable[[Any], Any]]] = [
    # selects
    ("select star", lambda c: c.table("items").select("*").order("name").execute()),
    ("select no args", lambda c: c.table("pairs").select().order("a").order("b").execute()),
    ("select columns with spaces", lambda c: c.table("items").select("id, name, n").order("id").execute()),
    ("select alias", lambda c: c.table("items").select("ident:id,name").order("id").execute()),
    ("select json path aliased", lambda c: c.table("items").select("id,kind:meta->>kind,nested:meta->nested").order("id").execute()),
    ("select json path deep", lambda c: c.table("items").select("x:meta->nested->>x,arr:meta->nested->arr").order("id").execute()),
    ("select json path unaliased", lambda c: c.table("items").select("id,meta->>kind,meta->nested").order("id").execute()),
    ("select json index", lambda c: c.table("items").select("first:meta->nested->arr->0,raw0:raw->0").order("id").execute()),
    ("select cast", lambda c: c.table("items").select("id,n::text,price::text").order("id").execute()),
    ("select all types", lambda c: c.table("items").select("big,price,ratio,flag,at,day,meta,raw,tags,ids,mood,note,score").order("id").execute()),
    ("select mixed case table", lambda c: c.table("MixedCase").select("*").execute()),
    ("select count exact", lambda c: c.table("items").select("id", count="exact").eq("flag", True).order("id").limit(1).execute()),
    ("select count zero", lambda c: c.table("items").select("id", count="exact").eq("name", "nobody").execute()),
    ("select star and path", lambda c: c.table("pairs").select("*,k:extra->>k").order("a").order("b").execute()),
    # filters
    ("eq text", lambda c: c.table("items").select("id").eq("name", "alpha").execute()),
    ("eq int on text column", lambda c: c.table("items").select("id").eq("n", 2).execute()),
    ("eq bool True", lambda c: c.table("items").select("id").eq("flag", True).order("id").execute()),
    ("eq bool False", lambda c: c.table("items").select("id").eq("flag", False).order("id").execute()),
    ("eq uuid", lambda c: c.table("items").select("name").eq("id", I1).execute()),
    ("eq None on text", lambda c: c.table("items").select("id").eq("note", None).execute()),
    ("eq None on uuid", lambda c: c.table("items").select("id").eq("owner", None).execute()),
    ("eq bad uuid", lambda c: c.table("items").select("id").eq("id", "not-a-uuid").execute()),
    ("eq enum", lambda c: c.table("items").select("id").eq("mood", "calm").order("id").execute()),
    ("eq date", lambda c: c.table("items").select("id").eq("day", "2026-12-02").execute()),
    ("neq", lambda c: c.table("items").select("id").neq("name", "alpha").order("id").execute()),
    ("gt and lt timestamps", lambda c: c.table("items").select("id").gt("at", "2026-12-01T12:00:00+00:00").lt("at", "2026-12-04T00:00:00Z").order("id").execute()),
    ("gte and lte numbers", lambda c: c.table("items").select("id").gte("price", 3).lte("price", 10.5).order("id").execute()),
    ("gt float on real", lambda c: c.table("items").select("id").gt("score", 1.4).order("id").execute()),
    ("datetime filter", lambda c: c.table("items").select("id").gte("at", dt.datetime(2026, 12, 2, 11, 30, tzinfo=UTC)).order("id").execute()),
    ("is null", lambda c: c.table("items").select("id").is_("n", "null").execute()),
    ("is None", lambda c: c.table("items").select("id").is_("n", None).execute()),
    ("is true", lambda c: c.table("items").select("id").is_("flag", "true").order("id").execute()),
    ("is True", lambda c: c.table("items").select("id").is_("flag", True).order("id").execute()),
    ("not is null", lambda c: c.table("items").select("id").not_.is_("note", "null").order("id").execute()),
    ("not in", lambda c: c.table("items").select("id").not_.in_("name", ["alpha", "beta"]).order("id").execute()),
    ("in uuids", lambda c: c.table("items").select("name").in_("id", [I1, I3]).order("name").execute()),
    ("in with comma value", lambda c: c.table("items").select("id").in_("note", ["has, comma", "Note"]).order("id").execute()),
    ("in empty", lambda c: c.table("items").select("id").in_("name", []).execute()),
    ("in generator", lambda c: c.table("items").select("id").in_("n", (x for x in [1, 2])).order("id").execute()),
    ("like percent", lambda c: c.table("items").select("id").like("name", "%ta").order("id").execute()),
    ("like star", lambda c: c.table("items").select("id").like("name", "*ta*").order("id").execute()),
    ("like underscore", lambda c: c.table("items").select("id").like("name", "_lpha").execute()),
    ("ilike", lambda c: c.table("items").select("id").ilike("name", "gam%").execute()),
    ("json path eq", lambda c: c.table("items").select("id").eq("meta->>kind", "a").order("id").execute()),
    ("json deep eq", lambda c: c.table("items").select("id").eq("meta->nested->>x", "1").execute()),
    ("json path is null", lambda c: c.table("items").select("id").is_("meta->>kind", "null").order("id").execute()),
    ("match", lambda c: c.table("pairs").select("v").match({"a": "x", "b": 2}).execute()),
    ("not match negates the first only", lambda c: c.table("pairs").select("v").not_.match({"a": "x", "b": 1}).order("v").execute()),
    ("or simple", lambda c: c.table("items").select("id").or_("n.is.null,n.gt.3").order("id").execute()),
    ("or with timestamp", lambda c: c.table("items").select("id").or_("at.is.null,at.lt.2026-12-02T00:00:00+00:00").order("id").execute()),
    ("or nested and", lambda c: c.table("pairs").select("v").or_("and(a.eq.x,b.eq.2),and(a.eq.y,b.eq.1)").order("v").execute()),
    ("or like json path", lambda c: c.table("items").select("id").or_("meta->>step.like.try:*,meta->>step.eq.tempo:try").order("id").execute()),
    ("or ilike with spaces", lambda c: c.table("items").select("id").or_("name.ilike.%alp%,note.ilike.%no te%").order("id").execute()),
    ("or not", lambda c: c.table("items").select("id").or_("n.not.eq.1,n.is.null").order("id").execute()),
    ("or in", lambda c: c.table("items").select("id").or_("name.in.(alpha,beta),n.eq.5").order("id").execute()),
    ("or quoted value", lambda c: c.table("items").select("id").or_('note.eq."has, comma",n.eq.5').order("id").execute()),
    ("or and filters", lambda c: c.table("items").select("id").eq("flag", True).or_("n.eq.1,n.eq.4").order("id").execute()),
    ("not or negates the next filter", lambda c: c.table("items").select("id").not_.or_("n.eq.1,n.eq.2").eq("name", "alpha").order("id").execute()),
    # order, limit, range, Supabase's row cap
    ("order desc", lambda c: c.table("items").select("id,n").order("n", desc=True).execute()),
    ("order nullsfirst", lambda c: c.table("items").select("id,n").order("n", nullsfirst=True).execute()),
    ("order nullslast desc", lambda c: c.table("items").select("id,n").order("n", desc=True, nullsfirst=False).execute()),
    ("order json path", lambda c: c.table("items").select("id").order("meta->>kind").order("id").execute()),
    ("order two", lambda c: c.table("pairs").select("*").order("a", desc=True).order("b").execute()),
    ("limit", lambda c: c.table("items").select("id").order("id").limit(2).execute()),
    ("limit zero", lambda c: c.table("items").select("id").order("id").limit(0).execute()),
    ("range", lambda c: c.table("items").select("id").order("id").range(1, 3).execute()),
    ("range past the end", lambda c: c.table("items").select("id").order("id").range(10, 20).execute()),
    ("offset", lambda c: c.table("items").select("id").order("id").limit(2).offset(3).execute()),
    ("range with count", lambda c: c.table("items").select("id", count="exact").order("id").range(0, 1).execute()),
    ("max rows without limit", lambda c: len(c.table("many").select("i").order("i").execute().data)),
    ("max rows over limit", lambda c: len(c.table("many").select("i").order("i").limit(1200).execute().data)),
    ("max rows count", lambda c: (lambda r: [len(r.data), r.count])(c.table("many").select("i", count="exact").order("i").execute())),
    ("max rows range", lambda c: c.table("many").select("i").order("i").range(1495, 1499).execute()),
    ("max rows function", lambda c: len(c.rpc("f_many", {}).execute().data)),
    # read errors
    ("missing table", lambda c: c.table("nope").select("*").execute()),
    ("missing column in select", lambda c: c.table("items").select("id,nope").execute()),
    ("missing column in filter", lambda c: c.table("items").select("id").eq("nope", 1).execute()),
    ("text operator on int", lambda c: c.table("items").select("id").like("n", "1%").execute()),
    # writes
    ("insert one", lambda c: c.table("uniq").insert({"k": "c", "v": 3}).execute()),
    ("insert applies defaults", lambda c: c.table("uniq").insert({"k": "d"}).execute()),
    ("insert many with uneven keys", lambda c: c.table("uniq").insert([{"k": "e", "v": 5}, {"k": "f"}]).execute()),
    ("insert minimal", lambda c: c.table("uniq").insert({"k": "g", "v": 1}, returning="minimal").execute()),
    ("insert every type", lambda c: c.table("items").insert({
        "id": "00000000-0000-0000-0000-000000000009", "name": "zeta", "n": 9, "big": 12345678901234,
        "price": "1.239", "ratio": 0.5, "flag": True, "at": "2026-12-05T08:00:00+02:00",
        "day": "2026-12-05", "meta": {"a": [1, {"b": None}], "s": "x"}, "raw": [1, 2],
        "tags": ["p", "q,r"], "ids": [I1], "mood": "tense", "note": "nøte \U0001F600",
        "score": 2.25, "owner": None}).execute()),
    ("insert jsonb string and number", lambda c: c.table("pairs").insert([{"a": "j", "b": 1, "extra": "plain"}, {"a": "j", "b": 2, "extra": 5}]).execute()),
    ("insert empty object", lambda c: c.table("uniq").insert({}).execute()),
    ("insert unique violation", lambda c: c.table("uniq").insert({"k": "a", "v": 9}).execute()),
    ("insert foreign key violation", lambda c: c.table("children").insert({"item_id": "00000000-0000-0000-0000-0000000000ff", "label": "x"}).execute()),
    ("insert unknown column", lambda c: c.table("uniq").insert({"k": "h", "nope": 1}).execute()),
    ("insert bad type", lambda c: c.table("uniq").insert({"k": "i", "v": "abc"}).execute()),
    ("insert generated column", lambda c: c.table("gen").insert({"a": 3, "b": 1}).execute()),
    ("insert beside a generated column", lambda c: c.table("gen").insert({"a": 3}).execute()),
    ("upsert merges on a conflict", lambda c: c.table("uniq").upsert({"k": "a", "v": 100}, on_conflict="k").execute()),
    ("upsert inserts a new row", lambda c: c.table("uniq").upsert({"k": "z", "v": 26}, on_conflict="k").execute()),
    ("upsert ignores a duplicate", lambda c: c.table("uniq").upsert({"k": "b", "v": 200}, on_conflict="k", ignore_duplicates=True).execute()),
    ("upsert ignore inserts a new row", lambda c: c.table("uniq").upsert({"k": "y", "v": 25}, on_conflict="k", ignore_duplicates=True).execute()),
    ("upsert on the primary key", lambda c: c.table("pairs").upsert({"a": "x", "b": 1, "v": "ONE"}).execute()),
    ("upsert a list on a composite key", lambda c: c.table("pairs").upsert([{"a": "x", "b": 2, "v": "TWO"}, {"a": "w", "b": 9, "v": "new"}], on_conflict="a,b").execute()),
    ("upsert conflict target with a space", lambda c: c.table("pairs").upsert({"a": "x", "b": 2, "v": "two again"}, on_conflict="a, b").execute()),
    ("upsert minimal", lambda c: c.table("uniq").upsert({"k": "a", "v": 101}, on_conflict="k", returning="minimal").execute()),
    ("upsert a list ignoring the primary key", lambda c: c.table("pairs").upsert([{"a": "y", "b": 1, "v": "no"}, {"a": "y", "b": 5, "v": "five"}], ignore_duplicates=True).execute()),
    ("upsert a conflict target with no constraint", lambda c: c.table("uniq").upsert({"k": "a", "v": 1}, on_conflict="v").execute()),
    ("update one", lambda c: c.table("uniq").update({"v": 55, "note": "upd"}).eq("k", "c").execute()),
    ("update matches nothing", lambda c: c.table("uniq").update({"v": 1}).eq("k", "nobody").execute()),
    ("update json and array", lambda c: c.table("items").update({"meta": {"kind": "u"}, "tags": ["t"]}).eq("id", I1).execute()),
    ("update minimal", lambda c: c.table("uniq").update({"v": 56}, returning="minimal").eq("k", "c").execute()),
    ("update with is null", lambda c: c.table("uniq").update({"note": "was null"}).is_("note", "null").eq("k", "d").execute()),
    ("update with or", lambda c: c.table("uniq").update({"note": "or"}).or_("k.eq.e,k.eq.f").execute()),
    ("update with a json path filter", lambda c: c.table("items").update({"note": "kind a"}).eq("meta->>kind", "a").execute()),
    ("update unknown column", lambda c: c.table("uniq").update({"nope": 1}).eq("k", "c").execute()),
    ("delete one", lambda c: c.table("uniq").delete().eq("k", "g").execute()),
    ("delete minimal", lambda c: c.table("uniq").delete(returning="minimal").eq("k", "z").execute()),
    ("delete in", lambda c: c.table("uniq").delete().in_("k", ["e", "f"]).execute()),
    ("delete with or", lambda c: c.table("pairs").delete().or_("a.eq.j,v.eq.new").execute()),
    ("insert into a missing table", lambda c: c.table("nope").insert({"a": 1}).execute()),
    ("update a missing table", lambda c: c.table("nope").update({"a": 1}).eq("a", 2).execute()),
    ("delete from a missing table", lambda c: c.table("nope").delete().eq("a", 2).execute()),
    ("rows after the writes", lambda c: c.table("uniq").select("k,v,note").order("k").execute()),
    ("pairs after the writes", lambda c: c.table("pairs").select("*").order("a").order("b").execute()),
    ("items after the writes", lambda c: c.table("items").select("id,name,note,meta,tags").order("id").execute()),
    # functions
    ("rpc void", lambda c: c.rpc("f_void", {"p_x": 1}).execute()),
    ("rpc boolean", lambda c: c.rpc("f_bool", {"p_user": I1}).execute()),
    ("rpc int without arguments", lambda c: c.rpc("f_int", {}).execute()),
    ("rpc default argument", lambda c: c.rpc("f_text", {"p_a": "a"}).execute()),
    ("rpc both arguments", lambda c: c.rpc("f_text", {"p_a": "a", "p_b": "b"}).execute()),
    ("rpc jsonb", lambda c: c.rpc("f_json", {"p": {"x": [1, None, "s"], "y": 1.5}}).execute()),
    ("rpc jsonb string argument", lambda c: c.rpc("f_json", {"p": "str"}).execute()),
    ("rpc json keeps key order", lambda c: c.rpc("f_json_plain", {"p": {"b": 2, "a": 1}}).execute()),
    ("rpc null jsonb", lambda c: c.rpc("f_jsonb_null", {}).execute()),
    ("rpc setof a table", lambda c: c.rpc("f_setof_items", {"p_limit": 2}).execute()),
    ("rpc returns table", lambda c: c.rpc("f_table", {"p_n": 3}).execute()),
    ("rpc returns a one-column table", lambda c: c.rpc("f_table1", {"p_n": 2}).execute()),
    ("rpc one row", lambda c: c.rpc("f_one_item", {"p_id": I1}).execute()),
    ("rpc one row that is not there", lambda c: c.rpc("f_one_item", {"p_id": "00000000-0000-0000-0000-0000000000ff"}).execute()),
    ("rpc setof int", lambda c: c.rpc("f_setof_int", {"p_n": 3}).execute()),
    ("rpc setof jsonb", lambda c: c.rpc("f_setof_jsonb", {}).execute()),
    ("rpc out parameters", lambda c: c.rpc("f_out", {"p_n": 4}).execute()),
    ("rpc one out parameter", lambda c: c.rpc("f_out1", {"p_n": 4}).execute()),
    ("rpc arrays", lambda c: c.rpc("f_arr", {"p_ids": [I1, I1], "p_tags": ["a", "b", "c"]}).execute()),
    ("rpc empty arrays", lambda c: c.rpc("f_arr", {"p_ids": [], "p_tags": []}).execute()),
    ("rpc null array", lambda c: c.rpc("f_arr", {"p_ids": None, "p_tags": ["x"]}).execute()),
    ("rpc timestamptz", lambda c: c.rpc("f_ts", {"p_at": "2026-12-01T10:00:00Z"}).execute()),
    ("rpc numeric", lambda c: c.rpc("f_numeric", {}).execute()),
    ("rpc date", lambda c: c.rpc("f_date", {"p_d": "2026-12-31"}).execute()),
    ("rpc null text", lambda c: c.rpc("f_null_text", {}).execute()),
    ("rpc overload with one argument", lambda c: c.rpc("f_overload", {"p_a": 1}).execute()),
    ("rpc overload with two", lambda c: c.rpc("f_overload", {"p_a": 1, "p_b": 2}).execute()),
    ("rpc skips a middle default", lambda c: c.rpc("f_defaults", {"p_a": 1, "p_c": "x"}).execute()),
    ("rpc enum", lambda c: c.rpc("f_enum", {"p_m": "tense"}).execute()),
    ("rpc setof without arguments", lambda c: c.rpc("f_noargs_setof", {}).execute()),
    ("rpc bigint", lambda c: c.rpc("f_bigint", {}).execute()),
    ("rpc float", lambda c: c.rpc("f_float", {}).execute()),
    ("rpc text array", lambda c: c.rpc("f_text_arr", {}).execute()),
    ("rpc arguments in another order", lambda c: c.rpc("f_two", {"p_b": 2, "p_a": 40}).execute()),
    ("rpc that writes", lambda c: c.rpc("f_write", {"p_k": "rpc", "p_v": 1}).execute()),
    ("rpc that writes a duplicate", lambda c: c.rpc("f_write", {"p_k": "rpc", "p_v": 2}).execute()),
    ("rpc raises its own code", lambda c: c.rpc("f_raise", {"p_code": "P0001"}).execute()),
    ("rpc raises a class 22 code", lambda c: c.rpc("f_raise", {"p_code": "22023"}).execute()),
    ("rpc raises a plain error", lambda c: c.rpc("f_raise_plain", {}).execute()),
    ("rpc missing", lambda c: c.rpc("f_nope", {"p_a": 1}).execute()),
    ("rpc missing without arguments", lambda c: c.rpc("f_nope", {}).execute()),
    ("rpc missing with two arguments", lambda c: c.rpc("f_nope", {"p_a": 1, "p_b": 2}).execute()),
    ("rpc wrong argument name", lambda c: c.rpc("f_text", {"p_zzz": "a"}).execute()),
    ("rpc required argument missing", lambda c: c.rpc("f_defaults", {"p_b": 1}).execute()),
    ("rpc bad argument type", lambda c: c.rpc("f_date", {"p_d": "not a date"}).execute()),
]

# PostgREST's "Perhaps you meant ..." hint on a missing table or function is
# a guess from its schema cache; the direct path leaves the hint empty.
_GUESSED_HINT = {"PGRST202", "PGRST205"}


def _outcome(call: Callable[[Any], Any], client: Any) -> list:
    try:
        res = call(client)
    except Exception as err:  # noqa: BLE001 -- the error is the answer
        hint = getattr(err, "hint", None)
        if getattr(err, "code", None) in _GUESSED_HINT:
            hint = None
        # A row the database made up (a new uuid) is not part of the answer.
        details = getattr(err, "details", None)
        if isinstance(details, str) and details.startswith("Failing row contains"):
            details = "Failing row contains (...)"
        return ["error", getattr(err, "code", None), getattr(err, "message", str(err)),
                details, hint]
    if not hasattr(res, "data"):
        return ["value", res]
    return ["ok", res.data, res.count]


def _disposable() -> dict:
    parsed = psycopg2.extensions.parse_dsn(DSN)
    if not parsed.get("dbname", "").startswith("willab_direct_db_"):
        raise RuntimeError("Refusing a non-disposable database")
    if not RECORD_FROM and not parsed.get("host", "").startswith(("/tmp/willab-", "/private/tmp/willab-")):
        raise RuntimeError("Refusing a database outside the rehearsal socket")
    return parsed


@pytest.fixture(scope="module")
def direct(monkeypatch_module: Any) -> Any:
    _disposable()
    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(SCHEMA.read_text())
    conn.close()
    monkeypatch_module.setenv("DB_TRANSPORT", "postgres")
    monkeypatch_module.setenv("DATABASE_POOLER_URL", DSN)
    monkeypatch_module.setenv("DB_MAX_ROWS", "1000")
    from services import db_postgres

    class NoRest:
        """Every call here must be made directly; a fall-back fails."""
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"went to the REST API: {name}")

    return db_postgres.PgClient(NoRest())


@pytest.fixture(scope="module")
def monkeypatch_module() -> Any:
    patcher = pytest.MonkeyPatch()
    yield patcher
    patcher.undo()


def test_each_call_answers_as_postgrest(direct: Any) -> None:
    if RECORD_FROM:
        from postgrest import SyncPostgrestClient
        token = os.environ["DIRECT_DB_RECORD_TOKEN"]
        rest = SyncPostgrestClient(RECORD_FROM, headers={"Authorization": f"Bearer {token}"})
        recorded = {name: _outcome(call, rest) for name, call in CASES}
        # PostgREST's own trouble (no schema cache yet, a bad key) is not an
        # answer to record.
        trouble = {name: out for name, out in recorded.items()
                   if out[0] == "error" and str(out[1]).startswith(("PGRST00", "PGRST3"))}
        assert not trouble, f"PostgREST was not ready: {next(iter(trouble.items()))}"
        EXPECTED.write_text(json.dumps(recorded, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
    expected = json.loads(EXPECTED.read_text())
    assert sorted(expected) == sorted(name for name, _ in CASES)
    differences = []
    for name, call in CASES:
        got = json.loads(json.dumps(_outcome(call, direct)))
        if got != expected[name]:
            differences.append(f"{name}:\n  PostgREST: {expected[name]}\n  direct:    {got}")
    assert not differences, "\n".join(differences)

-- The direct database path's rehearsal (N787, services/db_postgres.py):
-- the column types and function shapes the backend reads and writes. The
-- test (tests/test_the_direct_path_answers_as_postgrest_postgres.py) runs
-- this file on its disposable database before every run, and compares the
-- direct path's answers with the ones PostgREST gave on the same data
-- (tests/fixtures/direct_database_path_expected.json).
DROP SCHEMA IF EXISTS public CASCADE;
CREATE SCHEMA public;
CREATE SCHEMA IF NOT EXISTS extensions;
DO $$ BEGIN CREATE ROLE anon NOLOGIN NOINHERIT; EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN CREATE ROLE authenticated NOLOGIN NOINHERIT; EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN CREATE ROLE service_role NOLOGIN NOINHERIT BYPASSRLS; EXCEPTION WHEN duplicate_object THEN NULL; END $$;
SET search_path = public;

create type mood as enum ('calm', 'tense');

create table items (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  n int,
  big bigint,
  price numeric(10,2),
  ratio double precision,
  flag boolean default false,
  at timestamptz,
  day date,
  meta jsonb default '{}'::jsonb,
  raw json,
  tags text[],
  ids uuid[],
  mood mood,
  note text,
  score real,
  owner uuid,
  constraint items_n_positive check (n is null or n >= 0)
);
alter table items enable row level security;  -- no policy: only the service role sees rows

create table pairs (a text, b int, v text, extra jsonb, primary key (a, b));
create table uniq (id bigserial primary key, k text unique, v int default 7, note text);
create table children (id bigserial primary key, item_id uuid references items(id) on delete cascade, label text);
create table "MixedCase" (id int primary key, "Label" text);
create table gen (id bigserial primary key, a int, b int generated always as (a * 2) stored);

insert into items (id, name, n, big, price, ratio, flag, at, day, meta, raw, tags, ids, mood, note, score, owner) values
 ('00000000-0000-0000-0000-000000000001', 'alpha', 1, 9007199254740993, 10.50, 0.1, true,  '2026-12-01 10:00:00.123456+00', '2026-12-01', '{"kind":"a","step":"try:1","nested":{"x":1,"arr":[1,2]}}', '{"a":1}', '{one,two}', '{00000000-0000-0000-0000-0000000000aa}', 'calm', null, 1.5, '00000000-0000-0000-0000-0000000000f1'),
 ('00000000-0000-0000-0000-000000000002', 'beta',  2, null, 3.00, 2.5, false, '2026-12-02 11:30:00+00', '2026-12-02', '{"kind":"b","step":"tempo:try"}', null, '{}', null, 'tense', 'has, comma', null, '00000000-0000-0000-0000-0000000000f1'),
 ('00000000-0000-0000-0000-000000000003', 'Gamma', null, 5, null, null, null, null, null, '{}', '[1,"x"]', null, null, null, 'quote " and \ back', 2, null),
 ('00000000-0000-0000-0000-000000000004', 'delta*star', 4, 7, 0.01, -1e-7, true, '2026-12-03 00:00:00+00', '2026-12-03', '{"kind":null}', null, '{"a,b"}', null, 'calm', '', 0, '00000000-0000-0000-0000-0000000000f2'),
 ('00000000-0000-0000-0000-000000000005', 'epsilon', 5, -3, 99.99, 1e20, false, '2026-12-04 23:59:59.999999+00', '2026-12-04', '{"kind":"a","step":"try:2"}', null, '{x}', null, 'tense', 'Note', 3, '00000000-0000-0000-0000-0000000000f2');
insert into pairs values ('x', 1, 'one', null), ('x', 2, 'two', '{"k":true}'), ('y', 1, 'uno', null);
insert into uniq (k, v) values ('a', 1), ('b', 2);
insert into children (item_id, label) values ('00000000-0000-0000-0000-000000000001', 'c1');
insert into "MixedCase" values (1, 'Hello');

-- Functions: every return shape.
create function f_void(p_x int) returns void language sql as $$ select $$;
create function f_bool(p_user uuid) returns boolean language sql as $$ select p_user is not null $$;
create function f_int() returns int language sql as $$ select 42 $$;
create function f_text(p_a text, p_b text default 'z') returns text language sql as $$ select p_a || p_b $$;
create function f_json(p jsonb) returns jsonb language sql as $$ select jsonb_build_object('got', p) $$;
create function f_json_plain(p json) returns json language sql as $$ select p $$;
create function f_jsonb_null() returns jsonb language sql as $$ select null::jsonb $$;
create function f_setof_items(p_limit int) returns setof items language sql as $$ select * from items order by name limit p_limit $$;
create function f_table(p_n int) returns table(x int, y text) language sql as $$ select g, 'v' || g from generate_series(1, p_n) g $$;
create function f_table1(p_n int) returns table(only_col int) language sql as $$ select g from generate_series(1, p_n) g $$;
create function f_one_item(p_id uuid) returns items language sql as $$ select * from items where id = p_id $$;
create function f_setof_int(p_n int) returns setof int language sql as $$ select generate_series(1, p_n) $$;
create function f_setof_jsonb() returns setof jsonb language sql as $$ select '{"a":1}'::jsonb union all select '[2]'::jsonb $$;
create function f_out(p_n int, out a int, out b text) language sql as $$ select p_n, 'b' || p_n $$;
create function f_out1(p_n int, out only_out int) language sql as $$ select p_n * 3 $$;
create function f_arr(p_ids uuid[], p_tags text[]) returns int language sql as $$ select coalesce(array_length(p_ids, 1), 0) * 10 + coalesce(array_length(p_tags, 1), 0) $$;
create function f_ts(p_at timestamptz) returns timestamptz language sql as $$ select p_at + interval '1 hour' $$;
create function f_numeric() returns numeric language sql as $$ select 1.50::numeric $$;
create function f_date(p_d date) returns date language sql as $$ select p_d + 1 $$;
create function f_null_text() returns text language sql as $$ select null::text $$;
create function f_overload(p_a int) returns text language sql as $$ select 'one' $$;
create function f_overload(p_a int, p_b int) returns text language sql as $$ select 'two' $$;
create function f_defaults(p_a int, p_b int default 5, p_c text default 'c') returns text language sql as $$ select p_a || ':' || p_b || ':' || p_c $$;
create function f_enum(p_m mood) returns mood language sql as $$ select p_m $$;
create function f_noargs_setof() returns setof pairs language sql as $$ select * from pairs order by a, b $$;
create function f_bigint() returns bigint language sql as $$ select 9007199254740993::bigint $$;
create function f_float() returns double precision language sql as $$ select 0.1::float8 + 0.2::float8 $$;
create function f_text_arr() returns text[] language sql as $$ select array['a', 'b,c', null] $$;
create function f_write(p_k text, p_v int) returns uniq language sql as $$ insert into uniq (k, v) values (p_k, p_v) returning * $$;
create function f_raise(p_code text) returns void language plpgsql as $$
begin
  raise exception 'boom %', p_code using errcode = p_code, detail = 'the detail', hint = 'the hint';
end $$;
create function f_raise_plain() returns int language plpgsql as $$ begin raise exception 'plain failure'; end $$;

grant usage on schema public, extensions to anon, authenticated, service_role;
grant all on all tables in schema public to service_role;
grant all on all sequences in schema public to service_role;
grant all on all functions in schema public to service_role;

create table many (i int primary key, tag text);
insert into many select g, 't' || (g % 3) from generate_series(1, 1500) g;
create function f_many() returns setof many language sql as $$ select * from many order by i $$;
create function f_two(p_a int, p_b int) returns int language sql as $$ select p_a + p_b $$;
grant all on many to service_role;
grant all on function f_many(), f_two(int, int) to service_role;

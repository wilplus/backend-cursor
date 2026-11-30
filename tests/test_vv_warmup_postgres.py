"""
STORY    As a new speaker, I want my saved spoken replies to build my baseline once.
OUTCOME
  O1  Concurrent clips add their own speech once. A failed save or unusable audio adds none.
  O2  Erasing a saved answer removes its contribution. A purged account cannot recreate it.
PROVES   O1 -> test_distinct_warmup_uploads_are_merged_and_retries_count_once,
               test_unmeasured_or_rolled_back_audio_never_advances_the_baseline
         O2 -> test_redaction_and_hard_clear_each_remove_their_measured_speech_once,
               test_account_purge_refuses_late_warmup_audio_and_ancillary_writes,
               test_clear_keeps_the_voice_turn_key_without_audio_or_baseline,
               test_voice_append_waits_for_clear_to_release_the_owner_lock
WHY      N724, one persisted collection step per verified voice reply.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from uuid import uuid4

import psycopg2
from psycopg2.extras import Json
import pytest

DSN = os.environ.get("VV_WARMUP_REHEARSAL_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="disposable warm-up PostgreSQL only")
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


@pytest.fixture(scope="module", autouse=True)
def apply_migrations():
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor:
        cursor.execute("""
            CREATE SCHEMA auth;
            CREATE TABLE auth.users (id uuid PRIMARY KEY, deleted_at timestamptz);
            CREATE TABLE public.owner_principals (id uuid PRIMARY KEY, user_id uuid);
            CREATE TABLE public.owner_claim_events (source_owner_principal_id uuid, target_owner_principal_id uuid);
            CREATE TABLE public.account_deletion_requests (acquisition_principal_id uuid, state text);
            CREATE TABLE public.data_purge_requests (acquisition_principal_id uuid, project_id uuid);
            CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql AS 'SELECT NULL::uuid';
        """)
        guards = (MIGRATIONS / "a_chat_turn_keeps_its_artifact.sql").read_text()
        for name in ("owner_chat_linked_principals_v1", "owner_chat_may_write_v1"):
            prefix = f"CREATE OR REPLACE FUNCTION public.{name}("
            cursor.execute(prefix + guards.split(prefix, 1)[1].split("$$;", 1)[0] + "$$;")
        names = (
            "add_lounge_messages_table", "a_speaker_keeps_their_vv_baseline",
            "a_spoken_lounge_reply_keeps_its_recording", "a_saved_voice_answer_counts_toward_warmup_once",
        )
        cursor.execute("ALTER DEFAULT PRIVILEGES GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO service_role")
        for name in names:
            if name == "a_spoken_lounge_reply_keeps_its_recording":
                cursor.execute("ALTER TABLE public.lounge_messages ADD COLUMN chat_erased boolean DEFAULT false")
            source = (MIGRATIONS / f"{name}.sql").read_text()
            cursor.execute(source)
            cursor.execute(source)
        for table in ("lounge_messages", "user_vv_baseline", "lounge_voice_replies"):
            cursor.execute(f"""CREATE POLICY rehearsal_service_role ON public.{table}
                TO service_role USING (true) WITH CHECK (true)""")


def _new_turns(count):
    owner = str(uuid4())
    turns = [str(uuid4()) for _ in range(count)]
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor:
        cursor.execute("INSERT INTO auth.users (id) VALUES (%s)", (owner,))
        cursor.executemany("""
            INSERT INTO public.lounge_messages (id, user_id, client_id, role, kind, client_created_at, metadata)
            VALUES (%s, %s, %s, 'user', 'text', now(), '{"place":"speaking","voice_clip":true}'::jsonb)
        """, [(turn, owner, turn) for turn in turns])
    return owner, turns


def _attach(turn, seconds, rate, *, commit=True, measured=True):
    analysis = {"warmup": {"seconds": seconds, "cues": {
        "speech_rate_wpm": rate, "pitch_mean_st": 11, "pause_share": 0.2,
    }}} if measured else {}
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor:
        cursor.execute("SET LOCAL ROLE service_role")
        cursor.execute("""
            INSERT INTO public.lounge_voice_replies (message_id, content_type, audio, sha256, analysis)
            VALUES (%s, 'audio/wav', %s, %s, %s)
            ON CONFLICT (message_id) DO NOTHING
        """, (turn, psycopg2.Binary(b"saved audio"), "a" * 64, Json(analysis)))
        if not commit:
            conn.rollback()


def _baseline(owner):
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT speech_seconds, cues FROM public.user_vv_baseline WHERE user_id = %s", (owner,))
        return cursor.fetchone()


def test_distinct_warmup_uploads_are_merged_and_retries_count_once():
    owner, (first, second, final, after) = _new_turns(4)
    with ThreadPoolExecutor(max_workers=3) as workers:
        uploads = [
            workers.submit(_attach, first, 25, 100),
            workers.submit(_attach, first, 25, 100),
            workers.submit(_attach, second, 25, 140),
        ]
        for upload in uploads:
            upload.result(timeout=5)
    seconds, cues = _baseline(owner)
    assert seconds == 50
    assert cues["speech_rate_wpm"] == {"n": 2, "mean": 120, "m2": 800, "sd": 20}
    _attach(final, 10, 130)
    _attach(after, 20, 170)
    seconds, cues = _baseline(owner)
    assert seconds == 60
    assert cues["speech_rate_wpm"]["n"] == 3


def test_unmeasured_or_rolled_back_audio_never_advances_the_baseline():
    owner, (first, second) = _new_turns(2)
    _attach(first, 45, 120, commit=False)
    _attach(second, 45, 120, measured=False)
    assert _baseline(owner) is None
    _attach(first, 45, 120)
    assert _baseline(owner)[0] == 45


def test_redaction_and_hard_clear_each_remove_their_measured_speech_once():
    owner, (first, second) = _new_turns(2)
    _attach(first, 20, 100)
    _attach(second, 30, 140)
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor:
        cursor.execute("UPDATE public.lounge_messages SET chat_erased=true WHERE id=%s", (first,))
    seconds, cues = _baseline(owner)
    assert seconds == 30
    assert cues["speech_rate_wpm"] == {"n": 1, "m2": 0, "sd": 0, "mean": 140}
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor:
        cursor.execute("DELETE FROM public.lounge_messages WHERE user_id=%s", (owner,))
    assert _baseline(owner) == (0, {})


def test_account_purge_refuses_late_warmup_audio_and_ancillary_writes():
    owner, (turn,) = _new_turns(1)
    principal = str(uuid4())
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor:
        cursor.execute("INSERT INTO public.owner_principals VALUES (%s, %s)", (principal, owner))
        cursor.execute("INSERT INTO public.data_purge_requests VALUES (%s, NULL)", (principal,))
    with pytest.raises(psycopg2.Error, match="Voice baseline owner is unavailable"):
        _attach(turn, 60, 100)
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor, pytest.raises(
        psycopg2.Error, match="Voice baseline owner is unavailable",
    ):
        cursor.execute("INSERT INTO public.user_vv_baseline (user_id, appraisal) VALUES (%s, true)", (owner,))
        conn.rollback()
    assert _baseline(owner) is None


def test_clear_keeps_the_voice_turn_key_without_audio_or_baseline():
    owner, (turn,) = _new_turns(1)
    _attach(turn, 25, 120)
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor:
        cursor.execute("SET LOCAL ROLE service_role")
        cursor.execute("SELECT public.clear_lounge_thread_v1(%s)", (owner,))
        assert cursor.fetchone() == (True,)
        cursor.execute("""
            INSERT INTO public.lounge_messages (user_id, client_id, role, kind, body, client_created_at)
            VALUES (%s, %s, 'user', 'text', 'late retry', now()) ON CONFLICT (user_id, client_id) DO NOTHING
        """, (owner, turn))
        assert cursor.rowcount == 0
        cursor.execute("SELECT chat_erased, body, metadata FROM public.lounge_messages WHERE id=%s", (turn,))
        assert cursor.fetchone() == (True, "", None)
        cursor.execute("SELECT audio, analysis FROM public.lounge_voice_replies WHERE message_id=%s", (turn,))
        assert cursor.fetchone() == (None, None)
    assert _baseline(owner) == (0, {})
    with pytest.raises(psycopg2.Error):
        _attach(turn, 25, 120)
    assert _baseline(owner) == (0, {})


def test_voice_append_waits_for_clear_to_release_the_owner_lock():
    owner, _ = _new_turns(0)
    with psycopg2.connect(DSN) as conn, conn.cursor() as cursor:
        # Exercise the owner graph lock. The auth.users foreign key would
        # also wait on a locked auth row and could mask a missing trigger.
        cursor.execute("INSERT INTO public.owner_principals VALUES (%s, %s)", (str(uuid4()), owner))
    with psycopg2.connect(DSN) as clear, clear.cursor() as clearing:
        clearing.execute("SELECT public.clear_lounge_thread_v1(%s)", (owner,))
        assert clearing.fetchone() == (True,)
        with psycopg2.connect(DSN) as retry, retry.cursor() as appending:
            appending.execute("SET LOCAL lock_timeout = '250ms'")
            with pytest.raises(psycopg2.errors.LockNotAvailable):
                appending.execute("""
                    INSERT INTO public.lounge_messages (user_id, client_id, role, kind, client_created_at, metadata)
                    VALUES (%s, %s, 'user', 'text', now(), '{"voice_clip":true}'::jsonb)
                """, (owner, str(uuid4())))
            retry.rollback()

"""STORY A speaker can open New chat twice and keep every draft they have already started.

OUTCOME Overlapping requests share one untouched draft. Sent messages and unfinished edits keep their own chat.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
import time
from uuid import uuid4

import psycopg2
import pytest


def test_overlapping_opens_return_the_same_chat():
    dsn = os.environ.get("IPHONE_CHAT_REHEARSAL_DSN")
    if not dsn:
        pytest.skip("Needs the disposable PostgreSQL rehearsal")
    assert psycopg2.extensions.parse_dsn(dsn)["dbname"] == "willab_iphone_chat_rehearsal"
    user, label = str(uuid4()), "open-chat-" + uuid4().hex[:12]
    open_sql = "SELECT public.open_empty_own_chat(%s, 'New chat', ARRAY[]::uuid[])"
    with closing(psycopg2.connect(dsn)) as observer, closing(psycopg2.connect(dsn)) as first:
        observer.autocommit = True
        with observer.cursor() as watch:
            watch.execute("INSERT INTO auth.users (id, email) VALUES (%s, %s)", (user, user + "@example.test"))
            with first.cursor() as opened:
                opened.execute(open_sql, (user,))
                initial = opened.fetchone()[0]
            assert initial["created"] is True

            def concurrent_open():
                with closing(psycopg2.connect(dsn, application_name=label)) as second, second.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '10s'")
                    cursor.execute(open_sql, (user,))
                    result = cursor.fetchone()[0]
                    second.commit()
                    return result

            with ThreadPoolExecutor(max_workers=1) as clients:
                second_open = clients.submit(concurrent_open)
                try:
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline:
                        watch.execute("SELECT wait_event_type, wait_event FROM pg_stat_activity WHERE application_name=%s", (label,))
                        if watch.fetchone() == ("Lock", "advisory"):
                            break
                        time.sleep(0.02)
                    else:
                        pytest.fail("The second independent connection never waited for the user's open-chat lock")
                finally:
                    first.commit()
                reopened = second_open.result(timeout=10)
            assert reopened["created"] is False
            assert reopened["chat"]["id"] == initial["chat"]["id"]
            watch.execute("SELECT count(*) FROM public.own_chats WHERE user_id = %s AND empty_draft", (user,))
            assert watch.fetchone() == (1,)


def test_reuse_protects_unsent_edits_legacy_chats_and_sent_messages():
    dsn = os.environ.get("IPHONE_CHAT_REHEARSAL_DSN")
    if not dsn:
        pytest.skip("Needs the disposable PostgreSQL rehearsal")
    assert psycopg2.extensions.parse_dsn(dsn)["dbname"] == "willab_iphone_chat_rehearsal"
    user = str(uuid4())
    with closing(psycopg2.connect(dsn)) as connection, connection.cursor() as cursor:
        cursor.execute("INSERT INTO auth.users (id) VALUES (%s)", (user,))
        cursor.execute("INSERT INTO own_chats(user_id,title) VALUES (%s,'Nowy czat') RETURNING id", (user,))
        legacy = str(cursor.fetchone()[0])

        def opened(protected=()):
            cursor.execute("SELECT open_empty_own_chat(%s,'Nowy czat',%s::uuid[])", (user, list(protected)))
            return cursor.fetchone()[0]["chat"]["id"]

        first = opened()
        assert first != legacy and first == opened()
        second = opened([first])
        assert first != second
        cursor.execute("""INSERT INTO lounge_messages(user_id,client_id,client_created_at,body,kind,role,metadata)
                          VALUES (%s,%s,now(),'hello','text','user',jsonb_build_object('chat_id',%s::text))""",
                       (user, str(uuid4()), second))
        assert opened() not in (first, second, legacy)
        cursor.execute("SELECT count(*) FROM own_chats WHERE user_id = %s", (user,))
        assert cursor.fetchone() == (4,)

"""GUARD: Saved founder conversation data follows the source and curator erasure boundaries.
OUTCOME: Erasure scrubs the associated audio and chat, and prevents a late write.
"""
from uuid import uuid4

import psycopg2
import pytest

from tests import test_real_take_reviews_postgres as reviews
from tests.test_training_consent_postgres import DSN, _one, _receipt

pytestmark = pytest.mark.skipif(not DSN, reason="disposable rehearsal database only")
db = reviews.db
policy = reviews.policy
processing_version = reviews.processing_version
training_policy = reviews.training_policy
source = reviews.source


def _insert_demo(db, source, audio_object=None):
    review = source["review"] if audio_object else None
    return _one(db, """
        INSERT INTO public.founder_clip_chat_events
            (id, curator_id, scope, review_id, source_audio_object_id, kind, detail, audio)
        VALUES (gen_random_uuid(), %s, %s, %s, %s, 'demonstration', '{"transcript":"Private demo"}', 'SUQz')
        RETURNING id
    """, (source["curator"], review or "katie-fosdem-2025", review, audio_object))


@pytest.fixture
def curator(db, source, policy):
    _one(db, "INSERT INTO auth.users (id, email) VALUES (%s, %s) RETURNING id",
         (source["curator"], f"founder-chat-{uuid4()}@example.org"))
    _receipt(db, source["curator_principal"], policy["version"])
    return source


def _assert_erased(db, event):
    assert _one(db, """
        SELECT curator_id IS NULL AND scope IS NULL AND source_audio_object_id IS NULL
            AND review_id IS NULL AND detail = '{}' AND audio IS NULL
        FROM public.founder_clip_chat_events WHERE id = %s
    """, (event,)) is True


def test_scrubbing_the_curator_erases_the_external_demo(db, curator):
    event = _insert_demo(db, curator)
    _one(db, "UPDATE auth.users SET email = NULL, deleted_at = now() WHERE id = %s RETURNING id", (curator["curator"],))
    _assert_erased(db, event)
    with pytest.raises(psycopg2.errors.ForeignKeyViolation):
        _insert_demo(db, curator)


@pytest.mark.parametrize("retention", ["claimed", "settled"])
def test_expiring_the_take_object_erases_only_its_chat(db, curator, retention):
    audio_object = reviews._add_audio_lineage(db, curator, curator["take"])
    assert reviews._save(db, curator)
    private = _insert_demo(db, curator, audio_object)
    external = _insert_demo(db, curator)
    if retention == "claimed":
        _one(db, """
            WITH run AS (
                INSERT INTO public.retention_cleaner_runs (requested_mode, mode, as_of, cleaner_version)
                VALUES ('live', 'live', now(), 'founder-chat-test') RETURNING id
            )
            INSERT INTO public.retention_cleaner_audio_claims (run_id, audio_object_id)
            SELECT run.id, %s FROM run RETURNING audio_object_id
        """, (audio_object,))
    else:
        _one(db, """
        WITH request AS (
            INSERT INTO public.data_purge_requests (acquisition_principal_id, trigger_kind, state, idempotency_key)
            VALUES (%s, 'retention_expiry', 'done', %s) RETURNING id
        )
        INSERT INTO public.processing_audio_object_deletion_events (
            audio_object_id, purge_request_id, acquisition_principal_id, storage_provider, bucket,
            object_key, exact_bytes_sha256, evidence_sha256)
        SELECT o.id, request.id, o.acquisition_principal_id, o.storage_provider, o.bucket,
               o.object_key, o.exact_bytes_sha256, repeat('8', 64)
          FROM public.processing_audio_objects o CROSS JOIN request WHERE o.id = %s RETURNING id
        """, (curator["principal"], str(uuid4()), audio_object))
    _assert_erased(db, private)
    assert _one(db, "SELECT audio FROM public.founder_clip_chat_events WHERE id = %s", (external,)) == "SUQz"
    with pytest.raises(psycopg2.errors.ForeignKeyViolation):
        _insert_demo(db, curator, audio_object)

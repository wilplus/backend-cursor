"""
STORY    One private AI example stays with the exact source clip.
OUTCOME  The same claim survives repeat requests and erasure follows the original source.
PROVES   test_fragment_example_keeps_one_recording_and_cannot_reappear_after_erasure.
"""
import uuid

import psycopg2.extras
import pytest

from tests import test_optional_consent_postgres as consent
from tests.test_real_take_reviews_postgres import DSN, _add_audio_lineage, _one, _take

db = consent.db
policy = consent.policy
principal = consent.principal

pytestmark = pytest.mark.skipif(not DSN, reason="disposable Voxtral rehearsal only")


def test_fragment_example_keeps_one_recording_and_cannot_reappear_after_erasure(db, policy, principal):
    consent._accept(db, policy, principal, [consent.OPTIONAL])
    assert _one(db, "SELECT public.get_phase1_consent_choices_v1(%s)", (principal,))["personalised_practice"]
    owner = _one(db, "SELECT user_id FROM public.owner_principals WHERE id = %s", (principal,))
    arc = _one(db, """
        INSERT INTO public.projects (id, owner_principal_id, display_name)
        VALUES (gen_random_uuid(), %s, 'Voxtral rehearsal') RETURNING id
    """, (principal,))
    take = _take(db, principal, arc, owner, 1)
    retry_take = _take(db, principal, arc, owner, 2)
    recording = _one(db, "SELECT recording_id FROM public.v2_sessions WHERE id = %s", (take,))
    snippet, first, second = [str(uuid.uuid4()) for _ in range(3)]
    audio_object = str(_add_audio_lineage(db, {"principal": principal, "project": arc}, take))
    _one(db, """
        INSERT INTO public.snippets(id, session_id, recording_id, user_id, start_offset_ms, duration_ms)
        VALUES (%s, %s, %s, %s, 900, 2600) RETURNING id
    """, (snippet, take, recording, owner))
    source_data = {"recording_id": str(recording), "start_ms": 900, "end_ms": 3500,
                   "audio_object_id": audio_object, "audio_sha256": "7" * 64, "line": "We decide together today."}
    practice_row = {"owner_user_id": owner, "project_id": arc, "take_session_id": take,
                    "snippet_id": snippet, "kind": "plain", "exact_passage": source_data["line"]}
    start_sql = "SELECT public.start_take_fragment_voxtral_practice_v1(%s, %s)"
    start_args = (psycopg2.extras.Json(practice_row), psycopg2.extras.Json(source_data))
    practice = _one(db, start_sql, start_args)
    assert practice and _one(db, start_sql, start_args) == practice
    sql = "SELECT public.write_take_fragment_voxtral_v1(%s, %s, %s, %s, %s, %s)"

    def submit(state, claim=first, actor=owner, data=source_data, audio=None):
        return _one(db, sql, (actor, practice, claim, state, psycopg2.extras.Json(data), audio))

    assert not submit("pending", actor=str(uuid.uuid4()))
    assert not submit("pending", data={**source_data, "start_ms": 899})
    assert submit("pending")
    assert not submit("pending", second)
    result = {**source_data, "duration_ms": 1600}
    assert not submit("ready", second, data=result, audio="SUQz")
    assert submit("ready", data=result, audio="SUQz")
    assert not submit("pending", second)
    assert _one(db, "SELECT voxtral_audio FROM public.confident_voice_practice WHERE id = %s", (practice,)) == "SUQz"
    assert submit("erase")
    assert _one(db, "SELECT voxtral_audio FROM public.confident_voice_practice WHERE id = %s", (practice,)) is None
    assert submit("pending", second)
    assert not submit("ready", data=result, audio="SUQz")
    assert not _one(db, """
        SELECT has_function_privilege('authenticated',
               'public.write_take_fragment_voxtral_v1(uuid,uuid,uuid,text,jsonb,text)', 'EXECUTE')
    """)

    assert submit("ready", second, data=result, audio="SUQz")
    other_recording = _one(db, "SELECT recording_id FROM public.v2_sessions WHERE id = %s", (retry_take,))
    with db.cursor() as cursor:
        cursor.execute("UPDATE public.v2_sessions SET recording_id = %s WHERE id = %s", (other_recording, take))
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
    """, (principal, f"purge-{uuid.uuid4()}", audio_object))
    assert _one(db, "SELECT voxtral_audio FROM public.confident_voice_practice WHERE id = %s", (practice,)) is None

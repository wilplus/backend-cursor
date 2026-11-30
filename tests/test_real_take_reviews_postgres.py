"""
STORY: The founder reviews the exact part of a real Take, independently of the Picker.
OUTCOME: Store one blind observation, version the coaching, and revoke both when the Take is ineligible.
PROVES: test_one_exact_observation_and_immutable_approved_versions,
    test_wrong_owner_and_a_project_pending_erasure_cannot_be_reviewed,
    test_a_transaction_started_before_withdrawal_cannot_recreate_a_review,
    test_erasing_one_project_removes_its_reviews_and_keeps_other_projects,
    test_pending_direct_purge_wins_against_a_waiting_save.
"""
from concurrent.futures import ThreadPoolExecutor
import uuid

import psycopg2
import psycopg2.extras
import pytest

from tests import test_phase1_processing_postgres as processing
from tests import test_project_purge_postgres as purge
from tests import test_a_deletion_completes_after_seven_days_postgres as deletion
from tests import test_training_consent_postgres as consent
from tests.test_training_consent_postgres import DSN, _grant, _one, _principal, _receipt, _withdraw

db = consent.db
processing_version = consent.processing_version
training_policy = consent.training_policy
policy = processing.policy
fake_storage = purge.fake_storage

pytestmark = pytest.mark.skipif(not DSN, reason="disposable confident-moment rehearsal only")


def _take(db, principal, project, user, index):
    take, recording = (str(uuid.uuid4()) for _ in range(2))
    _one(db, """
        INSERT INTO public.v2_sessions (
            id, user_id, arc_id, project_id, owner_principal_id, take_index, source, analysis_state)
        VALUES (%s, %s, %s, %s, %s, %s, 'audit_upload', 'ready') RETURNING id
    """, (take, user, project, project, principal, index))
    _one(db, """
        INSERT INTO public.recordings (id, session_v2_id, recording_origin, user_id)
        VALUES (%s, %s, 'willab_lab', %s) RETURNING id
    """, (recording, take, user))
    _one(db, "UPDATE public.v2_sessions SET recording_id = %s WHERE id = %s RETURNING id",
         (recording, take))
    return take


@pytest.fixture
def source(db, policy, training_policy):
    principal = _principal(db)
    user = _one(db, "SELECT user_id FROM public.owner_principals WHERE id = %s", (principal,))
    _receipt(db, principal, policy["version"])
    grant = _grant(db, principal)["id"]
    project = _one(db, """
        INSERT INTO public.projects (id, owner_principal_id, display_name)
        VALUES (gen_random_uuid(), %s, 'N729 quality check') RETURNING id
    """, (principal,))
    take = _take(db, principal, project, user, 1)
    curator_principal = _principal(db)
    curator = _one(db, "SELECT user_id FROM public.owner_principals WHERE id = %s", (curator_principal,))
    return {
        "principal": principal, "grant": grant, "take": take,
        "retry": _take(db, principal, project, user, 2),
        "project": project, "user": user, "curator": curator, "curator_principal": curator_principal,
        "review": str(uuid.uuid4()), "command": str(uuid.uuid4()), "version": 0,
        "observation": {"kind": "error", "description": "The last words run together.", "words": "we decide today."},
        "nomination": {"id": "window-1", "start_ms": 200, "end_ms": 2500, "relation": "narrowed"},
        "approved": None, "better": None,
    }


def _save(db, source, **changes):
    values = {**source, **changes}
    fields = ("curator", "principal", "grant", "take", "recording", "review", "command", "version")
    values.setdefault("recording", _one(db, "SELECT recording_id FROM public.v2_sessions WHERE id = %s",
                                       (values["take"],)))
    args = [values[key] for key in fields] + [900, 2500]
    for key in ("observation", "nomination", "approved"):
        value = values[key]
        args.append(psycopg2.extras.Json(value) if value is not None else None)
    better = values["better"]
    better_recording = (_one(db, "SELECT recording_id FROM public.v2_sessions WHERE id = %s",
                             (better,)) if better else None)
    args.extend((better, better_recording))
    return _one(db, """
        SELECT public.save_real_take_review(
            %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s)
    """, args)


def test_one_exact_observation_and_immutable_approved_versions(db, source):
    observed = _save(db, source)
    assert _save(db, source, recording=str(uuid.uuid4())) is None
    assert (observed["start_ms"], observed["end_ms"]) == (900, 2500)
    assert observed["observation"]["words"] == "we decide today."
    assert _save(db, source) == observed
    assert _save(db, source, command=str(uuid.uuid4())) is None
    assert _save(db, source, nomination={"different": True}) is None
    assert _save(db, source, command=str(uuid.uuid4()), version=1, review=str(uuid.uuid4()),
                 observation=None, nomination=None, approved={"rewrite": "Decide today."}) is None
    approval = dict(version=1, command=str(uuid.uuid4()), observation=None, nomination=None,
                    approved={"rewrite": "Decide today."}, better=source["retry"])
    kept = _save(db, source, **approval)
    assert kept["better_take_id"] == source["retry"]
    assert kept["better_recording_id"]
    assert _save(db, source, **approval) == kept
    assert _save(db, source, **{**approval, "command": str(uuid.uuid4())}) is None
    later = _save(db, source, **{**approval, "version": 2, "command": str(uuid.uuid4()),
                                 "approved": {"delivery": "Pause before today."}})
    assert later["approved"] == {"delivery": "Pause before today."}
    assert _one(db, """SELECT array_agg(version ORDER BY version) FROM public.real_take_reviews
        WHERE review_id = %s""", (source["review"],)) == [0, 1, 2]


def test_wrong_owner_and_a_project_pending_erasure_cannot_be_reviewed(db, source):
    wrong = _take(db, source["principal"], source["project"], str(uuid.uuid4()), 3)
    assert _save(db, source, take=wrong) is None
    _one(db, "SELECT (public.request_project_deletion_v1(%s,%s,%s)).id",
         (source["principal"], source["project"], str(uuid.uuid4())))
    assert _save(db, source) is None


def test_a_transaction_started_before_withdrawal_cannot_recreate_a_review(db, source):
    assert _save(db, source)
    connection = psycopg2.connect(DSN)
    try:
        # Keep a transaction timestamp older than the withdrawal. The ledger
        # and Waiting Room check must still see the committed withdrawal.
        _one(connection, "SELECT now()")
        with ThreadPoolExecutor(max_workers=1) as workers:
            workers.submit(_withdraw, db, source["principal"], source["grant"]).result()
        assert _save(connection, source) is None
        assert _one(db, """SELECT withdrawn_at IS NOT NULL FROM public.real_take_reviews
            WHERE review_id = %s""", (source["review"],)) is True
    finally:
        connection.close()


def _add_audio_lineage(db, source, take):
    """The two exact synthetic objects the normal project erasure verifies."""
    _one(db, """
        WITH capture AS (
            SELECT id, recording_id FROM public.v2_sessions WHERE id = %(take)s
        ), receipt AS (
            SELECT id, policy_id FROM public.processing_authorization_receipts
            WHERE acquisition_principal_id = %(principal)s ORDER BY accepted_at DESC LIMIT 1
        ), snapshot AS (
            INSERT INTO public.processing_authorization_snapshots (
                acquisition_principal_id, receipt_id, policy_id, purpose_id,
                operation_kind, source_recording_id, authority_evidence_sha256)
            SELECT %(principal)s, receipt.id, receipt.policy_id, 'recording_voice_processing',
                   'recording_upload', capture.recording_id, repeat('6', 64) FROM receipt, capture
            RETURNING id
        ), attempt AS (
            INSERT INTO public.processing_recording_attempts (
                id, acquisition_principal_id, project_id, recording_id,
                upload_idempotency_key, authorization_snapshot_id)
            SELECT capture.recording_id, %(principal)s, %(project)s, capture.recording_id,
                   gen_random_uuid()::text, snapshot.id FROM capture, snapshot RETURNING id
        )
        INSERT INTO public.processing_audio_objects (
            acquisition_principal_id, recording_attempt_id, storage_provider, bucket,
            object_key, byte_size, content_type, exact_bytes_sha256, verified_at, verification_method)
        SELECT %(principal)s, attempt.id, 'r2', 'take-audio', attempt.id::text || '.wav',
               21, 'audio/wav', repeat('7', 64), now(), 'read_after_write_sha256' FROM attempt RETURNING id
    """, {"take": take, "principal": source["principal"], "project": source["project"]})


def test_erasing_one_project_removes_its_reviews_and_keeps_other_projects(db, source, fake_storage):
    deletion._purge_ready(db)
    with db.cursor() as cursor:
        cursor.execute("GRANT DELETE ON public.recordings TO service_role")
    _add_audio_lineage(db, source, source["take"])
    _add_audio_lineage(db, source, source["retry"])
    assert _save(db, source)
    other_project = _one(db, """
        INSERT INTO public.projects (id, owner_principal_id, display_name)
        VALUES (gen_random_uuid(), %s, 'Other project') RETURNING id
    """, (source["principal"],))
    other_take = _take(db, source["principal"], other_project, source["user"], 1)
    other_id = str(uuid.uuid4())
    assert _save(db, source, take=other_take, review=other_id, command=str(uuid.uuid4()))
    _, request = purge._confirmed_project_deletion(db, source)
    purge.ProjectPurgeOrchestrator(purge._Database(db)).run(request)
    assert _one(db, """
        SELECT state FROM public.data_purge_targets
        WHERE purge_request_id = %s AND target_ref = 'dependency:real_take_reviews_by_take'
    """, (request,)) == "deleted"
    assert _one(db, "SELECT count(*) FROM public.real_take_reviews WHERE review_id = %s",
                (source["review"],)) == 0
    assert _one(db, "SELECT count(*) FROM public.real_take_reviews WHERE review_id = %s",
                (other_id,)) == 1


@pytest.mark.parametrize("erasing", ["principal", "curator_principal"])
def test_pending_direct_purge_wins_against_a_waiting_save(db, source, erasing):
    pending = psycopg2.connect(DSN)
    try:
        _one(pending, """
            INSERT INTO public.data_purge_requests
                (acquisition_principal_id, trigger_kind, idempotency_key)
            VALUES (%s, 'lawful_deletion', %s) RETURNING id
        """, (source[erasing], str(uuid.uuid4())))
        # The request holds the same per-principal lock as the review.
        with db.cursor() as cursor:
            cursor.execute("SET lock_timeout = '100ms'")
        try:
            with pytest.raises(psycopg2.errors.LockNotAvailable):
                _save(db, source)
        finally:
            with db.cursor() as cursor:
                cursor.execute("RESET lock_timeout")
        pending.commit()
        assert _save(db, source) is None
    finally:
        pending.close()

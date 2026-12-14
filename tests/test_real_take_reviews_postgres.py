"""
STORY: The founder reviews the exact part of a real Take, independently of the Picker.
OUTCOME: Store one blind observation, version the coaching, and revoke both when the Take is ineligible.
    Erasing a Take still finishes when its voice reference is already gone.
PROVES: test_manual_tremble, test_one_exact_observation_and_immutable_approved_versions,
    test_skip_overrides_old_labels_until_an_explicit_correction,
    test_wrong_owner_and_a_project_pending_erasure_cannot_be_reviewed,
    test_a_transaction_started_before_withdrawal_cannot_recreate_a_review,
    test_deleting_a_take_whose_baseline_is_gone_succeeds,
    test_erasing_one_project_removes_its_reviews_and_keeps_other_projects,
    test_pending_direct_purge_wins_against_a_waiting_save,
    test_old_seal_keeps_its_catalog_and_cannot_gain_review_rows,
    test_unrelated_catalog_change_and_review_rows_keep_old_seals_closed,
    test_old_freezer_waiting_on_the_migration_cannot_seal_afterward,
    test_old_freeze_holding_a_manifest_can_finish_during_migration.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import time
import uuid

import psycopg2
import psycopg2.extras
import pytest

from services.data_purge import DataPurgeOrchestrator, _REAL_TAKE_REVIEW_CONTRACTS
from services.data_purge_project_scope import ProjectPurgeOrchestrator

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
def source(db, policy, training_policy, request):
    from services.corpus_split import corpus_split
    principal = _principal(db)
    while hasattr(request, "param") and corpus_split(str(principal)) != request.param:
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


def test_skip_overrides_old_labels_until_an_explicit_correction(db, source):
    take = source["take"]
    def decision():
        return _one(db, "SELECT trembling FROM public.ai_page_current_reviews WHERE take_id = %s AND moment_id = 'm'",
                    (take,))

    _one(db, """INSERT INTO public.ai_page_moments (take_id, moment_id, start_ms, end_ms, rules_version)
                VALUES (%s, 'm', 10, 3010, 'r1') RETURNING id""", (take,))
    label = """INSERT INTO public.ai_page_labels
               (take_id, moment_id, start_ms, end_ms, rules_version, labeled_by, trembling, labeled_at)
               VALUES (%s, 'm', 10, 3010, 'r1', %s, 'no', now() + %s::interval) RETURNING id"""
    _one(db, """INSERT INTO public.ai_page_labels
                (take_id, moment_id, start_ms, end_ms, rules_version, labeled_by, trembling, labeled_at,
                 fragment_start_ms, fragment_end_ms, cause, fragments)
                VALUES (%s, 'm', 10, 3010, 'r1', %s, 'yes', now() - interval '2 hours',
                        30, 550, 'searching', '[{"id":"f","start_ms":30,"end_ms":550,"cause":"searching"}]')
                RETURNING id""", (take, source["curator"]))
    for key, start in [("overlap", 3009), ("adjacent", 3010)]:
        _one(db, """INSERT INTO public.ai_page_moments (take_id, moment_id, start_ms, end_ms, rules_version)
                    VALUES (%s, %s, %s, 6100, 'r1') RETURNING id""", (take, key, start))
    _one(db, label, (take, source["curator"], "-1 hour"))
    assert decision() == "no"
    _one(db, """INSERT INTO public.ai_page_labels
                (take_id, moment_id, start_ms, end_ms, rules_version, labeled_by, trembling, labeled_at,
                 fragment_start_ms, fragment_end_ms, cause, fragments)
                VALUES (%s, 'm', 10, 3010, 'r1', %s, 'yes', now() - interval '1 minute',
                        100, 1100, 'searching', '[{"id":"a"},{"id":"b"}]'::jsonb) RETURNING id""",
         (take, source["curator"]))
    assert decision() == "yes"
    assert _one(db, "SELECT jsonb_array_length(fragments) FROM public.ai_page_current_reviews WHERE take_id = %s",
                (take,)) == 2
    _one(db, """UPDATE public.ai_page_moments SET skipped_at = 'now'
                WHERE take_id = %s AND moment_id = 'm' RETURNING id""", (take,))
    assert decision() == "skip"
    assert _one(db, "SELECT count(*) FROM public.ai_page_labels WHERE take_id = %s", (take,)) == 3
    assert _one(db, """SELECT fragments IS NULL AND fragment_review IS NULL
                       FROM public.ai_page_current_reviews WHERE take_id = %s""", (take,))
    assert set(_one(db, "SELECT excluded_fragment_ids FROM public.ai_page_current_reviews WHERE take_id = %s",
                    (take,))) == {"a", "b", "f"}
    _one(db, """INSERT INTO public.ai_page_moments (take_id, moment_id, start_ms, end_ms, rules_version)
                VALUES (%s, 'reused', 8000, 10000, 'r1') RETURNING id""", (take,))
    _one(db, """INSERT INTO public.ai_page_labels
                (take_id, moment_id, start_ms, end_ms, rules_version, labeled_by, trembling,
                 fragment_start_ms, fragment_end_ms, cause, fragments)
                VALUES (%s, 'reused', 8000, 10000, 'r1', %s, 'yes', 8100, 9100, 'hard_word',
                        '[{"id":"f","start_ms":8100,"end_ms":9100,"cause":"hard_word"}]') RETURNING id""",
         (take, source["curator"]))
    excluded = "SELECT array_agg(moment_id ORDER BY moment_id) FROM public.ai_page_excluded_moments WHERE take_id = %s"
    assert _one(db, excluded, (take,)) == ["m", "overlap", "reused"]
    _one(db, label, (take, source["curator"], "1 hour"))
    assert _one(db, excluded, (take,)) is None
    assert decision() == "no"
    assert _one(db, "SELECT count(*) FROM public.ai_page_current_reviews WHERE take_id = %s", (take,)) == 2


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
    """The exact synthetic object the normal project erasure verifies."""
    return _one(db, """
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


def test_deleting_a_take_whose_baseline_is_gone_succeeds(db, source):
    user, take = source["user"], source["take"]
    contribution = {
        "source": "take", "seconds": 2.0,
        "samples": [{"snippet_id": "clip", "cues": {"pitch_mean_st": 4.0}}],
    }
    _one(db, """
        INSERT INTO auth.users (id, email) VALUES (%s, %s)
        ON CONFLICT (id) DO NOTHING RETURNING id
    """, (user, f"{user}@example.com"))
    _one(db, """
        INSERT INTO public.take_voice_contributions (take_id, user_id, contribution, applied)
        VALUES (%s, %s, %s, true) RETURNING take_id
    """, (take, user, psycopg2.extras.Json(contribution)))
    with db.cursor() as cursor:
        cursor.execute("DELETE FROM public.user_vv_baseline WHERE user_id = %s", (str(user),))
    assert _one(db, "SELECT public.change_vv_take_samples(%s, %s, -1)",
                (user, psycopg2.extras.Json(contribution))) is False
    assert str(_one(db, """
        DELETE FROM public.take_voice_contributions WHERE take_id = %s RETURNING take_id
    """, (take,))) == str(take)
    assert _one(db, "SELECT count(*) FROM public.take_voice_contributions WHERE take_id = %s",
                (take,)) == 0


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
    worker = purge.ProjectPurgeOrchestrator(purge._Database(db))
    worker.run(request)
    assert worker._manifest(request)["dependency_manifest_sha256"] == _REAL_TAKE_REVIEW_CONTRACTS["project"][1]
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


def _pre_rollout_seal(db, source, scope):
    if scope == "project":
        _, request = purge._confirmed_project_deletion(db, source)
        worker = ProjectPurgeOrchestrator(purge._Database(db))
    else:
        request = _one(db, """
            INSERT INTO public.data_purge_requests
                (acquisition_principal_id, trigger_kind, idempotency_key)
            VALUES (%s, 'retention_expiry', %s) RETURNING id
        """, (source["principal"], str(uuid.uuid4())))
        worker = DataPurgeOrchestrator(purge._Database(db))
    row = worker._request(request)
    catalog = worker._catalog()
    # The seal predates the review table, both AI-page tables, the speaker's
    # normal (voice contribution, spot lists, steady offer) and the cause pick.
    prior_catalog = [name for name in catalog["candidate_relations"]
                     if name not in {
                         "real_take_reviews", "ai_page_labels", "ai_page_moments",
                         "ai_page_cause_picks",
                         "tremble_ladder_rows", "tremble_drafts", "tremble_writer_accepts",
                         "take_voice_contributions", "take_spot_lists", "take_steady_picks",
                     }]
    catalog_hash = hashlib.sha256("\n".join(prior_catalog).encode()).hexdigest()
    prior, current = _REAL_TAKE_REVIEW_CONTRACTS[scope]
    assert worker._dependency_manifest_sha() == current
    graph = worker.build_subject_graph(str(row["acquisition_principal_id"]),
                                       frozenset(catalog["existing_allowlisted_relations"])).payload()
    statement = """
        INSERT INTO public.data_purge_inventory_manifests (
            purge_request_id, resolver_version, dependency_manifest_sha256,
            subject_graph, subject_graph_sha256, target_manifest_sha256, catalog_sha256
        ) VALUES (%s,%s,%s,%s,repeat('b',64),repeat('c',64),%s) RETURNING id
    """
    args = (request, worker.resolver_version, prior, psycopg2.extras.Json(graph), catalog_hash)
    # A worker with the old hash may still be in flight after deployment.
    with pytest.raises(psycopg2.errors.RaiseException, match="PURGE_REAL_TAKE_REVIEW_CATALOG_UPGRADED"):
        _one(db, statement, args)
    # Only the disposable fixture seeds a seal that predates the new trigger.
    db.autocommit = False
    try:
        with db, db.cursor() as cursor:
            cursor.execute("ALTER TABLE public.data_purge_inventory_manifests "
                           "DISABLE TRIGGER guard_pre_real_take_purge_manifest")
            _one(db, statement, args)
            cursor.execute("ALTER TABLE public.data_purge_inventory_manifests "
                           "ENABLE TRIGGER guard_pre_real_take_purge_manifest")
    finally:
        db.autocommit = True
    return worker, request


@pytest.mark.parametrize("scope", ["account", "project"])
def test_old_seal_keeps_its_catalog_and_cannot_gain_review_rows(db, source, scope):
    worker, request = _pre_rollout_seal(db, source, scope)
    before = worker._manifest(request)
    assert worker.freeze_inventory(request)["inventory_sha256"] == before["target_manifest_sha256"]
    assert _save(db, source) is None
    assert worker._manifest(request) == before


def test_unrelated_catalog_change_and_review_rows_keep_old_seals_closed(db, source, monkeypatch):
    worker, request = _pre_rollout_seal(db, source, "account")
    manifest = worker._manifest(request)
    catalog = worker._catalog()
    changed = sorted([*catalog["candidate_relations"], "other_subject_table"])
    monkeypatch.setattr(worker, "_catalog", lambda: {
        **catalog, "candidate_relations": changed,
        "catalog_sha256": hashlib.sha256("\n".join(changed).encode()).hexdigest(),
    })
    with pytest.raises(RuntimeError, match="PURGE_CATALOG_CHANGED_AFTER_FREEZE"):
        worker._assert_frozen_contract(manifest, request)
    monkeypatch.undo()
    # A faulty pre-release writer would make the absence proof fail even
    # when both pinned dependency hashes and the reconstructed catalog match.
    _one(db, """
        INSERT INTO public.real_take_reviews (
            review_id, version, command_id, curator_id, principal_id, grant_id,
            take_id, recording_id, start_ms, end_ms, observation
        )
        SELECT %(review)s, 0, %(command)s, %(curator)s, %(principal)s, %(grant)s,
               id, recording_id, 900, 2500, %(observation)s
        FROM public.v2_sessions WHERE id = %(take)s RETURNING review_id
    """, {**source, "observation": psycopg2.extras.Json(source["observation"])})
    with pytest.raises(RuntimeError, match="PURGE_REAL_TAKE_REVIEW_SCOPE_NOT_EMPTY"):
        worker.freeze_inventory(request)


def test_old_freezer_waiting_on_the_migration_cannot_seal_afterward(db, source):
    request = _one(db, """
        INSERT INTO public.data_purge_requests
            (acquisition_principal_id, trigger_kind, idempotency_key)
        VALUES (%s, 'retention_expiry', %s) RETURNING id
    """, (source["principal"], str(uuid.uuid4())))
    writer = psycopg2.connect(DSN)
    migration = psycopg2.connect(DSN)
    try:
        writer.set_session(isolation_level="REPEATABLE READ")
        assert _one(writer, "SELECT count(*) FROM public.data_purge_inventory_manifests WHERE purge_request_id=%s",
                    (request,)) == 0
        with migration.cursor() as cursor:
            cursor.execute("ALTER TABLE public.data_purge_inventory_manifests "
                           "ENABLE TRIGGER guard_pre_real_take_purge_manifest")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_one, writer, """
                INSERT INTO public.data_purge_inventory_manifests (
                    purge_request_id,resolver_version,dependency_manifest_sha256,subject_graph,
                    subject_graph_sha256,target_manifest_sha256,catalog_sha256
                ) VALUES (%s,%s,%s,'{}',repeat('a',64),repeat('b',64),repeat('c',64))
                RETURNING id
            """, (request, DataPurgeOrchestrator.resolver_version, _REAL_TAKE_REVIEW_CONTRACTS["account"][0]))
            deadline = time.monotonic() + 3
            blocked = []
            try:
                while not blocked and time.monotonic() < deadline:
                    blocked = _one(db, "SELECT pg_blocking_pids(%s)", (writer.get_backend_pid(),))
                    if not blocked:
                        time.sleep(.01)
                assert migration.get_backend_pid() in blocked
            finally:
                migration.commit()
            with pytest.raises(psycopg2.errors.RaiseException, match="PURGE_REAL_TAKE_REVIEW_CATALOG_UPGRADED"):
                future.result(timeout=3)
    finally:
        writer.close()
        migration.close()


def test_old_freeze_holding_a_manifest_can_finish_during_migration(db, source):
    worker, existing = _pre_rollout_seal(db, source, "account")
    frozen = worker._manifest(existing)
    request = _one(db, """
        INSERT INTO public.data_purge_requests
            (acquisition_principal_id, trigger_kind, idempotency_key)
        VALUES (%s, 'retention_expiry', %s) RETURNING id
    """, (source["principal"], str(uuid.uuid4())))
    migration_sql = (
        Path(__file__).resolve().parents[1]
        / "migrations/a_real_take_keeps_an_exact_blind_review.sql"
    ).read_text()
    legacy = psycopg2.connect(DSN)
    migration = psycopg2.connect(DSN)
    try:
        # Seed the interval before the compatibility trigger is installed.
        with db.cursor() as cursor:
            cursor.execute("ALTER TABLE public.data_purge_inventory_manifests "
                           "DISABLE TRIGGER guard_pre_real_take_purge_manifest")
        with legacy.cursor() as cursor:
            cursor.execute("SELECT id FROM public.data_purge_requests WHERE id=%s FOR UPDATE", (request,))
            cursor.execute("""
                INSERT INTO public.data_purge_inventory_manifests (
                    purge_request_id,resolver_version,dependency_manifest_sha256,subject_graph,
                    subject_graph_sha256,target_manifest_sha256,catalog_sha256
                ) VALUES (%s,%s,%s,%s,%s,%s,%s)
            """, (request, frozen["resolver_version"], frozen["dependency_manifest_sha256"],
                  psycopg2.extras.Json(frozen["subject_graph"]), frozen["subject_graph_sha256"],
                  frozen["target_manifest_sha256"], frozen["catalog_sha256"]))
        with ThreadPoolExecutor(max_workers=1) as pool, migration.cursor() as cursor:
            future = pool.submit(cursor.execute, migration_sql)
            deadline = time.monotonic() + 3
            blocked = []
            try:
                while not blocked and time.monotonic() < deadline:
                    blocked = _one(db, "SELECT pg_blocking_pids(%s)", (migration.get_backend_pid(),))
                    if not blocked:
                        time.sleep(.01)
                assert legacy.get_backend_pid() in blocked
                with legacy.cursor() as old:
                    old.execute("SET LOCAL lock_timeout='500ms'")
                    old.execute("UPDATE public.data_purge_requests SET state='in_progress' WHERE id=%s",
                                (request,))
            except Exception:
                legacy.rollback()
                raise
            else:
                legacy.commit()
            future.result(timeout=6)
        migration.commit()
        assert worker.freeze_inventory(request)["inventory_sha256"] == frozen["target_manifest_sha256"]
    finally:
        legacy.close()
        migration.close()
        with db.cursor() as cursor:
            cursor.execute("ALTER TABLE public.data_purge_inventory_manifests "
                           "ENABLE TRIGGER guard_pre_real_take_purge_manifest")


@pytest.mark.parametrize("source", ["train", "test"], indirect=True)
def test_manual_tremble(db, source, monkeypatch, request):
    """Actual founder HTTP, first-write trigger, N806 view and windows. No audio or fit."""
    from types import SimpleNamespace
    import numpy as np
    from flask import Flask
    import auth
    from config import Config
    from routes import admin
    from routes.v2 import ai_page as route
    from scripts import train_tremble
    from services import ai_page, corpus_split, db_postgres
    from tests.test_tremble_detector import _track

    monkeypatch.setenv("DB_TRANSPORT", "postgres")
    monkeypatch.setenv("DATABASE_POOLER_URL", DSN)
    monkeypatch.setattr(db_postgres, "_pools", {})
    client = db_postgres.PgClient(None)
    take, founder = str(source["take"]), str(source["curator"])
    clips = [{"id": "m", "start_offset_ms": 3000, "duration_ms": 2500}]
    def session(tid):
        return client.table("v2_sessions").select("*").eq("id", tid).execute().data[0]
    api = SimpleNamespace(client=client, v2_get_session_by_id=session,
                          get_mlc2_training_consent_status=lambda pid: consent._status(db, pid),
                          get_recording=lambda *a, **k: {"audio_url": "fixture"},
                          get_snippets_by_session=lambda *a, **k: clips)
    def moment(ident, a, b):
        _one(db, """INSERT INTO public.ai_page_moments (take_id,moment_id,start_ms,end_ms,rules_version)
                    VALUES (%s,%s,%s,%s,'r1') RETURNING id""", (take, ident, a, b))
    moment("m", 3000, 5500)
    # The released fixture omits service-role access to owner_principals.
    # Supply this test Take's ownership only. Keep the real grant/withdrawal RPC.
    def owned(_, rows):
        return [dict(row, principal=str(source["principal"])) for row in rows
                if row["id"] == take and str(row["owner_principal_id"]) == str(source["principal"])]
    monkeypatch.setattr(ai_page, "_eligible", owned)
    monkeypatch.setattr(ai_page, "_recording_rows", lambda *_: {})
    monkeypatch.setattr(route, "db", api)
    monkeypatch.setattr(Config, "ADMIN_EMAIL", "founder@example.invalid")
    monkeypatch.setattr(auth, "verify_supabase_token", lambda token: {"sub": founder, "email": Config.ADMIN_EMAIL})
    monkeypatch.setattr(admin, "is_admin", lambda uid: uid == founder)
    monkeypatch.setattr(ai_page, "_timings", lambda *_: [dict(text="again", start_ms=4100, end_ms=5100)])
    monkeypatch.setattr(ai_page, "_playback", lambda *_: (None, 6000))
    monkeypatch.setattr(ai_page, "_keep_causes", lambda *_: None)
    monkeypatch.setattr(ai_page.cause_picker_vv, "stored_moment_ids", lambda *_: set())
    monkeypatch.setattr(ai_page.pitch_review, "review_order", lambda _, moments: moments)
    monkeypatch.setattr(train_tremble.vv_suite, "_recording_pcm", lambda _: np.zeros(1))
    monkeypatch.setattr(train_tremble.detector, "contour", lambda _: _track())
    app = Flask(__name__)
    endpoint = "/api/v2/admin/ai-page/"
    app.add_url_rule(endpoint + "<recording_id>", view_func=route.ai_page_recording, methods=["GET", "POST"])
    http = app.test_client()
    url = endpoint + take
    headers = {"Authorization": "Bearer synthetic"}
    def post(**fields):
        res = http.post(url, headers=headers, json={"moment_id": "m", **fields})
        assert res.status_code == 200, res.data
        return res.get_json()
    def read():
        res = http.get(url, headers=headers)
        assert res.status_code == 200, res.data
        return {m["id"]: m for m in res.get_json()["moments"]}
    def data():
        return [row for row in train_tremble.dataset(api) if row[1] == str(source["principal"])]
    assert http.get(url).status_code == 401
    assert "ranges" not in read()["m"]
    mark = {"start_ms": 3200, "end_ms": 4000}
    plan = post(action="listen", trembling="yes", mark=mark)
    part = dict(id=plan.get("mark", {}).get("id", "old"), **mark, cause="hard_word", kind="skip", comment="")
    final = dict(trembling="yes", fragments=[part], review=dict(choices={}, complete=True))
    post(action="confirm_cause", current=part["id"], fragments=[part], review=dict(choices={}, complete=False))
    post(**final)
    assert read()["m"]["fragments"][0]["id"] == part["id"]
    result = data()
    split = request.node.callspec.params["source"]
    assert split == corpus_split.corpus_split(str(source["principal"]))
    assert len(result) == 1 and result[0][0] == split
    assert len(result[0][2]) == 1 and result[0][2][0][0] == 1
    expected = train_tremble.detector.fragments(_track(), 3200, 4000, {})
    assert len(expected) == 11 and all(3200 <= a < b <= 4000 for a, b, _ in expected)
    np.testing.assert_array_equal(result[0][2][0][1], [x for _, _, x in expected])
    assert not plan["ranges"] and plan["mark"]["id"] == part["id"]
    def status(ident="m"):
        result = train_tremble.eligibility.check(api, take)
        return result[ident]["status"] if ident in result else result["status"]
    assert status() == split + "_pending_audio"
    assert post(action="listen", trembling="yes", mark=dict(mark, start_ms=3300)) == plan
    post(**final)
    assert read()["m"]["fragments"][0]["id"] == part["id"]
    assert len(data()[0][2]) == 1 and len(data()[0][2][0][1]) == 11
    labels = ai_page._latest(api, take)
    assert not list(ai_page.training_parts(labels["m"], ai_page.Exclusions(labels)))
    with monkeypatch.context() as m:
        m.setattr(train_tremble.detector, "contour", lambda _: (np.ones(600), np.zeros(600)))
        assert status() == split + "_pending_audio" and not data()
    with monkeypatch.context() as m:
        m.setattr(api, "v2_get_session_by_id", lambda tid: dict(session(tid), source="training_import"))
        assert status() == "check_permissions_identity_registration_or_split" and not data()
    print("proof", split, "11 positive windows, repeat 11, unvoiced 0, external 0")
    if split == "test":
        return

    # Edited intervals, uncertainty, additional fragments and restoration cannot
    # launder a correction. The original first listen remains immutable.
    for reason, changes in [
        ("changed", [dict(part, end_ms=4010)]),
        ("uncertain", [dict(part, cause="can't tell")]),
        ("mixed", [dict(part, id="added", start_ms=4200, end_ms=5000)]),
        ("changed", [part]),
    ]:
        post(**dict(final, fragments=changes))
        assert status() == reason and not data()
    post(trembling="skip")
    assert status() == "skipped" and read()["m"]["trembling"] == "skip" and not data()
    post(**final, replaces_skip=True)
    assert status() == "changed" and not data()

    # Guided exposure survives a reopened, allegedly unassisted manual edit.
    moment("guided", 3000, 5500)
    clips.append(dict(clips[0], id="guided"))
    guided = post(action="listen", moment_id="guided", trembling="yes")
    assert guided["ranges"] and "mark" not in guided
    assert post(action="listen", moment_id="guided", trembling="yes", mark=mark) == guided
    forged = dict(choices={}, complete=True, assisted=False, first_mark=plan["mark"],
                  version="independent-v1", first_at="now")
    post(**dict(final, moment_id="guided", review=forged))
    assert status("guided") == "guided_or_unverified" and not data()
    accepted = dict(guided["ranges"][0], id="guided1", cause="hard_word", kind="skip", comment="")
    post(moment_id="guided", trembling="yes", fragments=[accepted], review=dict(choices={"p1":"guided1"}, complete=True))
    assert status("guided") == "train_pending_audio" and len(data()[0][2]) == 1
    post(moment_id="guided", trembling="no", review=dict(choices={"p1": "reject"}, complete=True))
    assert status("guided") == "guided_or_unverified" and not data()

    moment("steady", 0, 3000)
    clips.append(dict(id="steady", start_offset_ms=0, duration_ms=3000))
    assert not post(action="listen", moment_id="steady", trembling="no")["ranges"]
    post(moment_id="steady", trembling="no", review=dict(choices={}, complete=False))
    assert read()["steady"]["trembling"] == "no" and status("steady") == "train_pending_audio"
    steady = data()[0][2]
    assert len(steady) == 1 and steady[0][0] == 0 and steady[0][1]
    moment("overlap", 2999, 4300)
    post(moment_id="overlap", trembling="skip")
    assert status("steady") == "skip_overlap" and not data()
    assert post(action="listen", moment_id="overlap", trembling="no")["answer"] == "no"
    post(moment_id="overlap", trembling="no", replaces_skip=True, review=dict(choices={}, complete=False))
    assert len(data()[0][2]) == 1
    _withdraw(db, source["principal"], source["grant"])
    assert not data()
    assert status("steady") == "ineligible_or_withdrawn"
    print("proof steady windows", len(steady[0][1]), "changed/mixed/guided/rejected/skip/withdrawn 0")

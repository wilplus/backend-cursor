#!/usr/bin/env bash
# Confident Moment Coaching Bundle — disposable rehearsal fixture builder.
#
# Verification infrastructure only. This builds throwaway local databases; it
# is never a production migration and applies nothing to a real environment.
#
# Two lanes exist because the suite's evidence needs both, and neither alone is
# sufficient:
#
#   released  Built from this repository's own released migrations. This is the
#             lane that catches schema-shaped drift — it is how the D11 trigger
#             registry was found to name two relations that do not exist
#             (`coach_ideal_text` / `user_ideal_edits`), which made the pending
#             migration unable to apply to production. Test helpers cannot run
#             here: they assume narrow fixture table shapes.
#
#   narrow    The tests/integration/*_prerequisites.sql narrow copies are laid
#             down FIRST, so their shapes win over the released CREATE TABLE IF
#             NOT EXISTS statements that follow, then a widen file adds the
#             released columns back as NULLABLE trailing columns. This is the
#             shape the behavioural helpers were written against (e.g. a
#             five-column processing_policy_versions inserted positionally), and
#             therefore the only lane that can execute the concurrency and
#             authorization race tests. Released files still run, for their
#             functions and triggers; a short, explicit relaxation block then
#             restores the narrow constraints the helpers assume.
#
# Usage:
#   tests/integration/confident_moment_rehearsal.sh released [dbname]
#   tests/integration/confident_moment_rehearsal.sh narrow   [dbname]
#
# Environment:
#   CONFIDENT_MOMENT_PGHOST / PGPORT / PGUSER  libpq connection to a DISPOSABLE
#                                              local cluster (never production)
#   CONFIDENT_MOMENT_TEST_PYTHON               python with pytest + psycopg2
#   CONFIDENT_MOMENT_CHECKPOINTS               optional, space-separated
#                                              <released file>=<database> pairs:
#                                              right after that file applies, the
#                                              lane is cloned under that name
#                                              (scripts/rehearsal_tier.sh cuts the
#                                              D4 lane this way)
#
# The database name must start with willab_confident_moment_ — the pytest
# fixture refuses anything else.
set -uo pipefail
cd "$(dirname "$0")/../.."

LANE="${1:?Supply a lane: released | narrow}"
DB="${2:-willab_confident_moment_${LANE}}"
case "$DB" in
  willab_confident_moment_*) ;;
  *) echo "Refusing a non-disposable database name: $DB" >&2; exit 2 ;;
esac

export PGHOST="${CONFIDENT_MOMENT_PGHOST:-127.0.0.1}"
export PGPORT="${CONFIDENT_MOMENT_PGPORT:-55432}"
export PGUSER="${CONFIDENT_MOMENT_PGUSER:-postgres}"
export LC_ALL=C LANG=C

log="$(mktemp "${TMPDIR:-/tmp}/confident-moment-rehearsal.XXXXXX")"
ok=0; skipped=0

# The narrow prerequisite files are mutually exclusive alternatives: each is a
# standalone fixture that CREATEs overlapping base tables and sets
# `\set ON_ERROR_STOP on` itself. Composing them requires a preprocessed copy
# whose CREATEs are idempotent and whose error stop is off. They are copied as
# a set into one directory so their `\ir` includes still resolve.
fixture_dir="$(mktemp -d "${TMPDIR:-/tmp}/confident-moment-fixtures.XXXXXX")"
trap 'rm -rf "$fixture_dir" "$log"' EXIT
for source_file in tests/integration/*.sql; do
  sed -e 's/^\\set ON_ERROR_STOP on/\\set ON_ERROR_STOP off/' \
      -e 's/\bCREATE TABLE \(IF NOT EXISTS \)\?/CREATE TABLE IF NOT EXISTS /g' \
      -e 's/\bCREATE INDEX \(IF NOT EXISTS \)\?/CREATE INDEX IF NOT EXISTS /g' \
      -e 's/\bCREATE UNIQUE INDEX \(IF NOT EXISTS \)\?/CREATE UNIQUE INDEX IF NOT EXISTS /g' \
      "$source_file" > "$fixture_dir/$(basename "$source_file")"
done

# A released migration must apply cleanly; a narrow prerequisite copy is one of
# several mutually exclusive alternatives, so it is applied best-effort and the
# statements that collide with an already-present definition are skipped.
hard() {
  : > "$log"
  if psql -q -d "$DB" -v ON_ERROR_STOP=1 -X -f "$1" >"$log" 2>&1; then
    ok=$((ok + 1)); printf '  ok      %s\n' "$(basename "$1")"
    checkpoint_after "$(basename "$1")"
  else
    printf '  FAILED  %s\n' "$(basename "$1")" >&2
    grep -m2 'ERROR:' "$log" | sed 's/^/          /' >&2
    exit 1
  fi
}
soft() {
  psql -q -d "$DB" -X -f "$fixture_dir/$(basename "$1")" >>"$log" 2>&1
  skipped=$((skipped + 1)); printf '  fixture %s\n' "$(basename "$1")"
}
# A chain checkpoint: the lane as it stands right after a named released file,
# cloned under a disposable name. Suites written against an earlier slice of
# the chain (later migrations install triggers their fixture helpers trip) run
# against a checkpoint, not the finished lane. Requested through
# CONFIDENT_MOMENT_CHECKPOINTS; an existing clone is kept, never rebuilt.
checkpoint_after() {
  local pair name
  for pair in ${CONFIDENT_MOMENT_CHECKPOINTS:-}; do
    [ "${pair%%=*}" = "$1" ] || continue
    name="${pair#*=}"
    case "$name" in
      willab_confident_moment_*) ;;
      *) echo "Refusing a non-disposable checkpoint name: $name" >&2; exit 2 ;;
    esac
    if [ "$(psql -X -tAc "SELECT 1 FROM pg_database WHERE datname='$name'" -d postgres 2>/dev/null)" = 1 ]; then
      printf '  checkpoint %s (exists; kept)\n' "$name"; continue
    fi
    if psql -q -d postgres -v ON_ERROR_STOP=1 -X -c "CREATE DATABASE \"$name\" TEMPLATE \"$DB\"" >>"$log" 2>&1; then
      printf '  checkpoint %s -> %s\n' "$1" "$name"
    else
      printf '  FAILED  checkpoint %s\n' "$name" >&2
      grep -m2 'ERROR:' "$log" | sed 's/^/          /' >&2
      exit 1
    fi
  done
}

echo "Building $LANE lane in $DB"
createdb "$DB" 2>/dev/null || echo "  (database already exists; reusing)"
psql -q -d "$DB" -v ON_ERROR_STOP=1 \
  -c "CREATE SCHEMA IF NOT EXISTS extensions" \
  -c "CREATE EXTENSION IF NOT EXISTS pgcrypto SCHEMA extensions" \
  -c "CREATE EXTENSION IF NOT EXISTS pgcrypto" \
  -c "CREATE SCHEMA IF NOT EXISTS auth" \
  -c "CREATE TABLE IF NOT EXISTS auth.users(
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), email text,
        raw_user_meta_data jsonb DEFAULT '{}'::jsonb,
        created_at timestamptz DEFAULT now())" \
  -c "ALTER DATABASE $DB SET search_path=public,extensions" >>"$log" 2>&1
# The rest of Supabase Auth's tables and columns that 0497 erases a deleted
# account's sign-in from: a narrow copy, completing the stub above.
psql -q -d "$DB" -v ON_ERROR_STOP=1 -X -f tests/integration/supabase_auth_prerequisites.sql >>"$log" 2>&1 \
  || { echo "  FAILED  supabase_auth_prerequisites.sql" >&2; grep -m2 'ERROR:' "$log" >&2; exit 1; }
for role in anon authenticated service_role; do
  psql -q -d "$DB" -c "DO \$\$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='$role') THEN CREATE ROLE $role NOLOGIN; END IF; END \$\$" >>"$log" 2>&1
done
psql -q -d "$DB" -c "GRANT USAGE ON SCHEMA auth,extensions TO anon,authenticated,service_role" >>"$log" 2>&1

hard migrations/add_coach_users_table.sql

if [ "$LANE" = "narrow" ]; then
  # Narrow copies are laid down FIRST so their shapes win: every released
  # CREATE TABLE below is IF NOT EXISTS and therefore skips them. The widen
  # file then adds, as NULLABLE trailing columns, whatever the released files
  # reference. Column order and nullability of the narrow copies are untouched,
  # so the positional INSERTs in the behavioural helpers keep working.
  soft tests/integration/mlc2_rehearsal_prerequisites.sql
  soft tests/integration/mlc3_exercise_foundation_prerequisites.sql
  soft tests/integration/mlc3_assignment_prerequisites.sql
  soft tests/integration/rpq_restoration_prerequisites.sql
  soft tests/integration/ideal_text_core_snapshot_prerequisites.sql
  soft tests/integration/confident_moment_narrow_widen.sql
  # The narrow copies define this with a different return type than MLC-2 does.
  psql -q -d "$DB" -c "DROP FUNCTION IF EXISTS public.assign_ml_speaker_split_v1(uuid,text)" >>"$log" 2>&1
else
  soft tests/integration/mlc2_rehearsal_prerequisites.sql
  # Build the real 0297 RecordingAttempt -> Take boundary rather than retaining
  # the narrow three/four-column stand-ins from the MLC-2 prerequisite file.
  # At this point nothing else references those two stand-ins, so a disposable
  # released rehearsal can replace them without CASCADE.  The v2 session and
  # append-only helper represent objects already released before 0297.
  soft tests/integration/take_feedback_policy_v3_prerequisites.sql
  psql -q -d "$DB" -v ON_ERROR_STOP=1 \
    -c "ALTER TABLE public.v2_sessions
        ADD COLUMN IF NOT EXISTS project_id uuid" \
    -c "DROP TABLE public.takes" \
    -c "DROP TABLE public.recording_attempts" \
    -c "CREATE OR REPLACE FUNCTION public.reject_canonical_feedback_mutation()
        RETURNS trigger LANGUAGE plpgsql AS \$\$
        BEGIN
          RAISE EXCEPTION 'canonical feedback evidence is append-only';
        END;
        \$\$" >>"$log" 2>&1
  hard migrations/add_processing_jobs.sql
  hard migrations/add_recording_attempt_take_boundary.sql
fi

hard migrations/add_mlc2_foundation.sql
hard migrations/add_mlc2_confidence_dark_contracts.sql
hard migrations/add_mlc2_confidence_producer_dark_integration.sql
hard migrations/add_mlc2_confidence_canary_readiness.sql
hard migrations/add_mlc2_consent_configuration.sql
hard migrations/fix_mlc2_pgcrypto_search_path.sql

if [ "$LANE" = "released" ]; then
  # Real phase-1 tables. These replace the narrow copies the helpers expect,
  # which is exactly why this lane runs schema checks and not behaviour.
  psql -q -d "$DB" -c "ALTER TABLE public.v2_sessions ADD COLUMN IF NOT EXISTS project_id uuid" >>"$log" 2>&1
  hard migrations/add_take_feedback_policy_v3_shadow.sql
  soft tests/integration/phase1_processing_prerequisites.sql
  hard migrations/add_phase1_processing_boundary.sql
  hard migrations/add_phase1_deletion_completion.sql
  hard migrations/add_take_feedback_policy_universal_v3_transition.sql
fi

soft tests/integration/mlc3_exercise_foundation_prerequisites.sql
hard migrations/add_mlc3_exercise_dark_foundation.sql

# B-4 (audit 2026-09-22). THE LANE HAD NO PRACTICE OBJECT TO PURGE, which is
# why nothing caught that `freeze_phase1_purge_inventory_v4` and
# `mark_phase1_storage_object_purged_v1` do not accept one. The orchestrator
# has emitted `source_relation = 'processing_practice_objects'` since 0334;
# both functions raise on it, so a subject with a single practice recording
# cannot be purged at all. The narrow practice tables 0334 references are
# already laid down by the fixture above; the released 0279 that defines them
# for real is NOT applied here, because it builds diagnostic_exercise first
# and that references public.journal_post — the whole Journal chain, a surface
# this lane does not carry and has no reason to.
hard migrations/add_practice_audio_objects.sql
soft tests/integration/mlc3_assignment_prerequisites.sql
hard migrations/add_mlc3_dark_assignment_frames.sql
soft tests/integration/rpq_restoration_prerequisites.sql
soft tests/integration/ideal_text_core_snapshot_prerequisites.sql

# owner_principals.user_id references auth.users, which is a stub in a
# disposable cluster (real Supabase owns that table). The behavioural helpers
# mint principals with synthetic user ids, so the constraint is a fixture
# artifact rather than a property under test. Disposable-only.
psql -q -d "$DB" -c "ALTER TABLE public.owner_principals
    DROP CONSTRAINT IF EXISTS owner_principals_user_id_fkey" >>"$log" 2>&1
# The server reads this table in production (0282 grants it); the narrow copy
# of the table came without the grant.
psql -q -d "$DB" -c "GRANT ALL ON TABLE public.owner_principals TO service_role" >>"$log" 2>&1

# Columns the narrow copies omit but the released ideal-text/feedback chain
# reads. Additive and disposable-only.
psql -q -d "$DB" -c "ALTER TABLE public.v2_sessions
    ADD COLUMN IF NOT EXISTS project_id uuid,
    ADD COLUMN IF NOT EXISTS take_index integer DEFAULT 1,
    ADD COLUMN IF NOT EXISTS recording_kind text DEFAULT 'spoken',
    ADD COLUMN IF NOT EXISTS paired_session_id uuid,
    ADD COLUMN IF NOT EXISTS analysis_state text DEFAULT 'ready',
    ADD COLUMN IF NOT EXISTS coach_review_assigned_to uuid" >>"$log" 2>&1
psql -q -d "$DB" -c "ALTER TABLE public.evidence_spans
    ADD COLUMN IF NOT EXISTS audio_ref text,
    ADD COLUMN IF NOT EXISTS take_id uuid,
    ADD COLUMN IF NOT EXISTS technical_metadata jsonb,
    ADD COLUMN IF NOT EXISTS task_type text" >>"$log" 2>&1

if [ "$LANE" = "narrow" ]; then
  # The narrow processing_purpose_registry copy omits columns the released
  # phase-1 file writes. Additive, disposable-only, and it makes the d4 helper
  # _enable_coach_review_for_fixture take its richer branch.
  hard migrations/add_processing_jobs.sql
  soft tests/integration/confident_moment_narrow_widen.sql
  psql -q -d "$DB" -c "ALTER TABLE public.processing_purpose_registry
      ADD COLUMN IF NOT EXISTS phase text,
      ADD COLUMN IF NOT EXISTS operational boolean NOT NULL DEFAULT false,
      ADD COLUMN IF NOT EXISTS authorizes_processing boolean NOT NULL DEFAULT false,
      ADD COLUMN IF NOT EXISTS capability_version text,
      ADD COLUMN IF NOT EXISTS reviewed_at timestamptz,
      ADD COLUMN IF NOT EXISTS retention_control_version text,
      ADD COLUMN IF NOT EXISTS deletion_control_version text,
      ADD COLUMN IF NOT EXISTS rights_control_version text" >>"$log" 2>&1
  # The D11 writer registry requires accept_phase1_processing_authorization_v1
  # and the purge writers. This file creates its tables with
  # CREATE TABLE IF NOT EXISTS and only adds RLS to existing ones, so applying
  # it AFTER the narrow fixtures installs the released functions while leaving
  # the narrow table shapes the behavioural helpers depend on untouched.
  hard migrations/add_phase1_processing_boundary.sql
  hard migrations/add_phase1_deletion_completion.sql
fi

if [ "$LANE" = "narrow" ]; then
  # The narrow fixture copies never carried these released constraints; this
  # lane only acquires them because phase-1 is applied above for its writer
  # functions. The behavioural helpers mint one active policy and one speaker
  # per context, so restore the narrow shape they were written against. The
  # released lane keeps all of them — production-shaped checking happens there.
  psql -q -d "$DB" \
    -c "DROP INDEX IF EXISTS public.processing_one_active_policy_idx" \
    -c "CREATE UNIQUE INDEX IF NOT EXISTS confident_moment_narrow_speaker_split_identity_idx
        ON public.ml_speaker_split_assignments(speaker_id, split_policy_version)" \
    -c "ALTER TABLE public.projects ALTER COLUMN display_name DROP NOT NULL" \
    -c "ALTER TABLE public.ml_speakers ALTER COLUMN identity_version DROP NOT NULL" >>"$log" 2>&1
fi

# 0354 replaces the two purge writers, so it must land after BOTH of their
# current definitions: mark_phase1_storage_object_purged_v1 from
# add_phase1_deletion_completion.sql and freeze_phase1_purge_inventory_v4 from
# add_mlc3_exercise_dark_foundation.sql. The narrow lane applies the deletion
# file in the block above, which is why this sits below it rather than beside
# the practice registry.
hard migrations/deletion_reaches_practice_objects.sql

# 0355 replaces issue_phase1_provider_permit_v1 and
# resolve_phase1_acquisition_principal_v1, both from
# add_phase1_processing_boundary.sql, which the narrow lane also applies in the
# block above.
hard migrations/authorization_binds_to_acquirer.sql

hard migrations/add_ideal_text_core_snapshot.sql
hard migrations/fix_ideal_text_core_pgcrypto_search_path.sql
hard migrations/add_mlc3_n1_source_pattern_provenance.sql
hard migrations/add_canonical_feedback_data_contract.sql
hard migrations/add_feedback_v3_serving_restoration.sql
hard migrations/add_mlc3_practice_foundation_restoration.sql
hard migrations/add_mlc3_fresh_offer_and_paired_review_restoration.sql
hard migrations/add_rooting_phrase_qualification_v1.sql
hard migrations/add_coach_guidance_delivery_d3.sql
hard migrations/add_mlc3_first_client_service_d2.sql
hard migrations/add_mlc3_coach_inline_exercise_authoring_d5.sql
hard migrations/add_mlc3_founder_canary_security_closure.sql
hard migrations/add_mlc3_general_user_service_d4.sql
# 0356 replaces record_mlc3_self_speaker_target_v1, which the file above
# defines — so it must land here, not at the end of the chain. The d4 lane is
# cloned from a checkpoint cut right after this pair, and the suite that
# exercises the speaker writer runs in that clone.
hard migrations/speaker_identity_the_table_accepts.sql
# 0357 adds accept_phase1_processing_authorization_v2 beside v1, which
# add_phase1_processing_boundary.sql defines and 0335 last replaced.
hard migrations/a_receipt_can_record_an_optional_yes.sql
# 0358 replaces get_phase1_processing_authorization_v1, from the boundary file.
hard migrations/status_knows_a_reacceptance.sql
# 0361 adds the choice record a person changes after accepting (turn the
# practice tick off, withdraw the sensitive-information consent). Twice: the
# apply/reapply idempotency check.
hard migrations/a_person_can_change_their_mind.sql
hard migrations/a_person_can_change_their_mind.sql

# The pending migration is unnumbered and absent from the manifest; applying it
# twice is the apply/reapply idempotency check.
hard migrations/add_confident_moment_coaching_bundle_v1.sql
hard migrations/add_confident_moment_coaching_bundle_v1.sql

# PRODUCTION ORDER FOR TWO D11 WRITERS (2026-09-25). The bundle above is
# applied last, but in the manifest 0335 and 0354 come AFTER it, and each
# re-issues from source text a writer the bundle closed at migration time.
# Applying the bundle last put its lock preambles onto bodies production never
# gave it, so the marker tests passed while production had lost both. Re-applying
# them here leaves the two functions as production has them: 0335's
# accept_phase1_processing_authorization_v1 and 0354's
# mark_phase1_storage_object_purged_v1, both without the preamble. 0365 then
# re-injects it. 0365 runs twice: the reapply is the idempotency check.
#
# Re-applying 0354 also resets freeze_phase1_purge_inventory_v4 to 0354's body.
# So every later file that replaces a function 0335 or 0354 defines must stay
# BELOW this block, in manifest order. Today that is 0362, which rebuilds the
# freeze. 0363 and 0364 come after it to keep manifest order.
hard migrations/enable_practice_phase1_purpose.sql
hard migrations/deletion_reaches_practice_objects.sql
# 0362 adds resolve_phase1_purge_subject_graph_v3 and replaces the freeze
# 0354 defines, above. Twice: the apply/reapply idempotency check.
hard migrations/an_account_deletion_can_start.sql
hard migrations/an_account_deletion_can_start.sql
# 0363 lists practice made for people who never ticked the box (founder
# decision 1). Twice: the apply/reapply idempotency check.
hard migrations/practice_made_without_the_tick.sql
hard migrations/practice_made_without_the_tick.sql
# 0364 adds project deletion requests (the picker's Delete becomes a request an
# operator confirms). Twice: the apply/reapply idempotency check.
hard migrations/a_project_deletion_can_be_requested.sql
hard migrations/a_project_deletion_can_be_requested.sql
hard migrations/two_d11_writers_take_their_locks_again.sql
hard migrations/two_d11_writers_take_their_locks_again.sql
# 0366 closes accept_phase1_processing_authorization_v2 (0357, applied above,
# the served acceptance writer), which 0327's registry never named. Twice: the
# reapply is the idempotency check.
hard migrations/the_optional_yes_takes_the_d11_locks.sql
hard migrations/the_optional_yes_takes_the_d11_locks.sql
# 0368 keeps a purged project row as a tombstone (its content wiped), because
# retained recording-attempt evidence points at it. Twice: idempotency.
hard migrations/a_project_row_is_kept_as_a_tombstone.sql
hard migrations/a_project_row_is_kept_as_a_tombstone.sql
# 0372 freezes the 80/20 exercise choice per (Take, moment). Twice: the
# apply/reapply idempotency check.
hard migrations/an_exercise_is_sometimes_something_new.sql
hard migrations/an_exercise_is_sometimes_something_new.sql
# 0373 adds the training-only consent record (P2, dark). Twice: the
# apply/reapply idempotency check.
hard migrations/a_training_yes_is_its_own_act.sql
hard migrations/a_training_yes_is_its_own_act.sql
# 0375 adds the separate training copies (P3, dark). Twice: the
# apply/reapply idempotency check.
hard migrations/training_copies_are_copies.sql
hard migrations/training_copies_are_copies.sql
# 0376 lets the copies go when the yes goes: the withdrawal marks them due,
# and the account purge reaches them. It re-issues the freeze (0362) and the
# object mark (0354) and re-injects the mark's D11 preamble. Twice: the
# apply/reapply idempotency check.
hard migrations/training_copies_go_when_the_yes_goes.sql
hard migrations/training_copies_go_when_the_yes_goes.sql
# 0377 keeps the old consent code off the training policy and makes the
# receipt writer refuse training as a tick. It edits v2's INSTALLED body, so
# 0366's D11 preamble stays. Twice: the apply/reapply idempotency check.
hard migrations/the_old_consent_code_ignores_the_training_yes.sql
hard migrations/the_old_consent_code_ignores_the_training_yes.sql
# 0378 adds data_purge_requests.project_id and narrows the nineteen
# "unfinished purge" predicates to account-wide requests, editing installed
# bodies in place (D11 preambles kept). Twice: apply/reapply idempotency.
hard migrations/a_project_deletion_pauses_only_its_project.sql
hard migrations/a_project_deletion_pauses_only_its_project.sql
# 0379 keeps a take's permanent record as an empty receipt (founder N12):
# a governed wipe of the listed content columns during a running purge.
# Twice: apply/reapply idempotency.
hard migrations/a_take_keeps_an_empty_receipt.sql
hard migrations/a_take_keeps_an_empty_receipt.sql
# 0380 lets one project be purged: project_deletion joins the purge kinds
# (the founder-approved CHECK swap), the project graph and freeze, the
# manifest scope guard, and the operator's confirm. Twice: apply/reapply.
hard migrations/one_project_can_be_purged.sql
hard migrations/one_project_can_be_purged.sql
# 0382 adds projects.archived_at (N14: Archive hides a project from the
# list; nothing is deleted). Twice: apply/reapply.
hard migrations/a_project_can_be_archived.sql
hard migrations/a_project_can_be_archived.sql
# 0383 adds v2_sessions.recording_id beside the legacy recording_1_id, with
# a backfill and a mirror trigger (safe rename, step 1 of 3). Twice:
# apply/reapply.
hard migrations/a_take_names_its_recording.sql
hard migrations/a_take_names_its_recording.sql
# 0384 records why each frozen exercise choice was made, written with the
# draw by assign_confident_voice_exercise_v2. Twice: apply/reapply.
hard migrations/an_exercise_remembers_why.sql
hard migrations/an_exercise_remembers_why.sql
# 0385 records the coach request when no exercise fits, and the coach's one
# resolution of it. Twice: apply/reapply.
hard migrations/a_coach_hears_when_nothing_fits.sql
hard migrations/a_coach_hears_when_nothing_fits.sql
# 0332 is the speaking error library itself, which 0386 alters. It was never
# in this chain because nothing here touched it until now. Standalone and
# idempotent. Twice: apply/reapply.
hard migrations/add_speaking_error_library.sql
hard migrations/add_speaking_error_library.sql
# 0386 adds the shadow stage to the speaking error library, the three
# spoken-word cues in it, and their silent verdict log. Twice: apply/reapply.
hard migrations/a_pattern_is_tested_silently_first.sql
hard migrations/a_pattern_is_tested_silently_first.sql
# 0387 records the speaker's client confirming an assigned exercise rendered,
# once per assignment. Twice: apply/reapply.
hard migrations/an_exercise_is_seen.sql
hard migrations/an_exercise_is_seen.sql
# 0388 records whether a coach-judged practice attempt sounded more confident
# than the original (internal, never a label). Twice: apply/reapply.
hard migrations/a_practice_sounds_more_confident.sql
hard migrations/a_practice_sounds_more_confident.sql
# 0390 lets the coach answer a practice recording the five ways the speaker
# does. Twice: apply/reapply.
hard migrations/a_coach_answers_practice_five_ways.sql
hard migrations/a_coach_answers_practice_five_ways.sql
# 0391 works the coach leg of "sounds more confident" out from the coach's
# before and after answers. Twice: apply/reapply.
hard migrations/sounds_more_confident_reads_the_coachs_two_answers.sql
hard migrations/sounds_more_confident_reads_the_coachs_two_answers.sql
# 0392 makes the canonical promotion take its own consent snapshot from the
# current bundled grant (Q1). Twice: apply/reapply.
hard migrations/the_promotion_freezes_the_consent_snapshot.sql
hard migrations/the_promotion_freezes_the_consent_snapshot.sql
# 0393 gives the legacy coach card its three confidence-chain wrappers
# (packet, render receipt, judgment + reveal) (Q2). Twice: apply/reapply.
hard migrations/the_coach_card_consumes_the_confidence_chain.sql
hard migrations/the_coach_card_consumes_the_confidence_chain.sql
# 0394 is the rings rollout mechanism: feature_rings, principal_rings, the
# check function and the write RPCs. Twice: apply/reapply.
hard migrations/a_feature_reaches_a_person_by_ring.sql
hard migrations/a_feature_reaches_a_person_by_ring.sql
# 0398 lets a coach-shared exercise be frozen as an assignment with its trace
# (the coach policy shape) and finds the render receipt's assignment under
# any policy. Twice: apply/reapply.
hard migrations/a_coach_pick_counts.sql
hard migrations/a_coach_pick_counts.sql
# 0399 keeps one immutable version row per save of the live exercise library
# (definition, AI draft, video lineage, transcript). Twice: apply/reapply.
hard migrations/an_exercise_keeps_its_versions.sql
hard migrations/an_exercise_keeps_its_versions.sql
# 0391 widens the request's kind and reason (every judgement reaches the
# coach); 0401 is the catalogue of signed lines; 0402 lets the coach answer
# a request in words, keeps the model's draft and records the (draft, final)
# pairs. 0402's third part (an error named on the moment itself) alters
# coach_moment_error_event, whose migration builds on the exercise library
# this lane does not carry (see above), so here that part is the no-op the
# migration degrades to. Each twice: apply/reapply idempotency.
hard migrations/every_judgement_reaches_the_coach.sql
hard migrations/every_judgement_reaches_the_coach.sql
hard migrations/a_signed_line_for_every_pattern.sql
hard migrations/a_signed_line_for_every_pattern.sql
hard migrations/a_coach_answers_in_words_too.sql
hard migrations/a_coach_answers_in_words_too.sql
# 0403: the Take-level word, a note as an answer, an answer's video. Twice.
hard migrations/a_word_for_this_take.sql
hard migrations/a_word_for_this_take.sql
# 0404: the ledger's weeks, the research role, the golden set. Twice.
hard migrations/the_ledger_keeps_its_weeks.sql
hard migrations/the_ledger_keeps_its_weeks.sql
# 0405: a pair remembers the yes. Twice.
hard migrations/a_pair_remembers_the_yes.sql
hard migrations/a_pair_remembers_the_yes.sql
hard migrations/a_model_learns_only_from_the_yes.sql
hard migrations/a_model_learns_only_from_the_yes.sql
hard migrations/a_practice_remembers_where_it_landed.sql
hard migrations/a_practice_remembers_where_it_landed.sql
hard migrations/a_moment_opens_before_it_is_judged.sql
hard migrations/a_moment_opens_before_it_is_judged.sql
hard migrations/a_practice_hears_what_changed.sql
hard migrations/a_practice_hears_what_changed.sql
# The released sharing view joins the Voice Album. Its migration creates
# the view only when the album already exists.
if [ "$LANE" = "released" ]; then
  hard migrations/add_voice_album.sql
fi
hard migrations/a_moment_may_be_lent_an_ear.sql
hard migrations/a_moment_may_be_lent_an_ear.sql
# 0411 (the coach panel's learning additions): four tables, additive
# columns, two widened checks, the shadow writer learns clip_kind. Twice:
# apply/reapply idempotency.
hard migrations/a_coach_keeps_swaps_and_hears_blind.sql
hard migrations/a_coach_keeps_swaps_and_hears_blind.sql
# 0412 redefines the training yes (0373): a receipt for the version that
# introduced training or any version activated after it. Twice:
# apply/reapply idempotency.
hard migrations/a_training_yes_counts_any_later_policy.sql
hard migrations/a_training_yes_counts_any_later_policy.sql
# 0414 redefines resolve_phase1_acquisition_principal_v1 (0355): a claimed
# guest that only accepted never displaces the account's own acceptance.
# Twice: apply/reapply idempotency.
hard migrations/an_acceptance_alone_never_displaces_the_account.sql
hard migrations/an_acceptance_alone_never_displaces_the_account.sql
# 0415: the V3 source read stops requiring the allowlist unless
# ring_settings.v3_requires_allowlist is true; the purge check stays. Twice.
hard migrations/v3_reaches_every_speaker.sql
hard migrations/v3_reaches_every_speaker.sql
# 0416: 'take_rewrite' joins the Paragraph revision actions, and the core
# read takes a Paragraph's lock from its row, not its newest revision. Twice.
hard migrations/a_take_rewrite_is_a_paragraph_revision.sql
hard migrations/a_take_rewrite_is_a_paragraph_revision.sql
# 0417: the practice attempt table's 1..3 cap gives way to >= 1. Twice.
hard migrations/an_attempt_after_the_third_saves.sql
hard migrations/an_attempt_after_the_third_saves.sql
# 0418: the owner-edit writer lets accept_rewrite_into_part_v1 change the
# text of the one protected Paragraph it names. Twice.
hard migrations/an_accepted_rewrite_may_change_a_protected_paragraph.sql
hard migrations/an_accepted_rewrite_may_change_a_protected_paragraph.sql
# 0421: the owner-edit writer names the revision it writes for the one
# Paragraph accept_rewrite_into_part_v1 names ('accepted_rewrite'). Twice.
hard migrations/an_accepted_rewrite_names_its_revision.sql
hard migrations/an_accepted_rewrite_names_its_revision.sql
# 0422: an account deletion waits seven days and can be cancelled; the
# status function counts it as a block; learning stops with the service; a
# project deletion keeps its window; the completion lease. It re-issues
# request_phase1_purge_v1 (0310), get_phase1_processing_authorization_v1
# (0358), refresh_feedback_pair_consent_v1 (0405),
# record_training_corpus_item_v1 (0375) and cancel_project_deletion_v1
# (0364), all applied above. Twice: apply/reapply.
hard migrations/a_deletion_completes_after_seven_days.sql
hard migrations/a_deletion_completes_after_seven_days.sql

# R-1 (audit 2026-09-22). 0299 created the two learning-surface tables with
# the same GRANT ALL TO service_role as 0296, and was never in this chain, so
# the lane could not show the grant it carried. Released lane only: its
# trigger reads projects.owner_principal_id, which the narrow shape lacks.
# Twice: apply/reapply idempotency.
if [ "$LANE" = "released" ]; then
  hard migrations/add_learning_surface_exposure_receipts.sql
  hard migrations/add_learning_surface_exposure_receipts.sql
  # 0389 revokes the write half of both grant blocks (0296, 0299) from
  # service_role and keeps SELECT where it was held. Twice: apply/reapply.
  hard migrations/canonical_tables_are_written_only_through_their_rpcs.sql
  hard migrations/canonical_tables_are_written_only_through_their_rpcs.sql
  # 0395 counts module 8: the release CHECKs name eight surfaces and the
  # readiness report gains an eighth row read from the exercise tables. Released
  # lane only, because it re-creates get_seven_surface_readiness_v1 over the
  # 0299 tables (0301 itself was never in this chain). Twice: apply/reapply.
  hard migrations/module_8_is_counted.sql
  hard migrations/module_8_is_counted.sql
fi

# 0423: the scheduled clean-up -- one definition of what is due, the run
# record, the run's writers, and the two guard openings (patched into the
# installed reject_canonical_feedback_mutation and
# reject_mlc3_general_service_mutation_v1). Released lane only: its suite,
# tests/test_retention_cleaner_postgres.py, runs there. Last, as in the
# manifest. Twice: apply/reapply idempotency.
if [ "$LANE" = "released" ]; then
  hard migrations/old_data_goes_on_a_schedule.sql
  hard migrations/old_data_goes_on_a_schedule.sql
fi

# 0424 lets a running purge delete the product records its frozen
# inventory names under the active v1.4 rule (retention schedule v1.4): the
# immutable-feedback trigger gains one governed DELETE branch. Released lane
# only, where the phase-1 purge tables live. After 0423, as in the
# manifest. Twice: apply/reapply idempotency.
if [ "$LANE" = "released" ]; then
  hard migrations/a_purge_deletes_the_product_records_it_froze.sql
  hard migrations/a_purge_deletes_the_product_records_it_froze.sql
fi

# 0425 gives the service role DELETE on the three job-plumbing tables the
# purge deletes with the account (phase1_processing_outbox,
# processing_job_carryovers, processing_orphan_objects), which 0310 left it
# SELECT on. Released lane only, after 0424, as in the manifest. Twice:
# apply/reapply idempotency.
if [ "$LANE" = "released" ]; then
  hard migrations/the_purge_can_delete_job_plumbing.sql
  hard migrations/the_purge_can_delete_job_plumbing.sql
fi

# 0426 re-issues four of 0423's functions (the log list without dev_bugs,
# N50 C4 B; the counter, the listing and the report with rule 4) and adds
# rule 4's definitions: token_ledger and llm_usage rows whose five years
# have ended (N50 P7). Its door to those two tables is guarded on them
# existing; this lane has neither, and the suite builds them and applies
# 0426 again in its own transaction. Released lane only, after 0425, as in
# the manifest. Twice: apply/reapply idempotency.
if [ "$LANE" = "released" ]; then
  hard migrations/financial_records_go_after_five_years.sql
  hard migrations/financial_records_go_after_five_years.sql
fi

# W6 (2026-10-05): a coach's original judgment stands (LOCKIN §5c, contract
# 34: label_revision.reconsideration) and each rating says why its clip was
# asked (K9 stamps on confidence_labels and label_revision). This lane has
# no label_revision, so that half is the no-op the migration degrades to;
# tests/test_a_coach_judgement_stands_postgres.py builds the released shape
# and applies it again in its own transaction. Released lane only, after
# 0426, as in the manifest. Twice: apply/reapply idempotency.
if [ "$LANE" = "released" ]; then
  hard migrations/a_coach_judgement_stands.sql
  hard migrations/a_coach_judgement_stands.sql
fi

# 0429: the confidence chain hears the training yes (N48.5 Q27 A). It
# re-issues ring_consent_is_current_v1, ring_consent_policy_exists_v1 and
# get_ring_confidence_readiness_v1 (0394), get_mlc2_confidence_canary_
# readiness_v1 (0377) and promote_recording_attempt_with_mlc2_confidence_v1
# (0392), all applied above, and adds the training snapshot, the speaker
# binding and the blind-rating reader. Released lane only, where its suite
# (tests/test_the_chain_hears_the_training_yes_postgres.py) and the chain's
# end-to-end suite run. After the migrations before it in the manifest.
# Twice: apply/reapply idempotency.
if [ "$LANE" = "released" ]; then
  hard migrations/the_chain_hears_the_training_yes.sql
  hard migrations/the_chain_hears_the_training_yes.sql
fi

# 0431 (N20, 2026-10-06): the shadow writer accepts the frame the code builds.
# Re-issues record_take_feedback_policy_v3_shadow_v3 from 0311 with the frame
# schema check on 'take-feedback-policy-v3-frame-v5', the version
# services/take_feedback_policy_v3.py has built since #893; -v3 and -v4 stay
# refused. Released lane only: 0311, which it replaces, is applied there and
# the function's tables live there. After 0430, as in the manifest. Twice:
# apply/reapply idempotency. Its suite,
# tests/test_the_shadow_writer_accepts_the_frame_the_code_builds_postgres.py,
# feeds the function a frame build_shadow_frame really made.
if [ "$LANE" = "released" ]; then
  hard migrations/the_shadow_writer_accepts_the_frame_the_code_builds.sql
  hard migrations/the_shadow_writer_accepts_the_frame_the_code_builds.sql
fi

# 0432 (N52.4, 2026-10-06): a Take may be shared with a community. Four
# tables (the general community seeded once) and the live view over
# snippets, which both lanes carry; a lane without snippets gets the tables
# and a notice. After 0431, as in the manifest. Twice: apply/reapply
# idempotency. Its suite: tests/test_a_take_may_be_shared_with_a_community_postgres.py.
hard migrations/a_take_may_be_shared_with_a_community.sql
hard migrations/a_take_may_be_shared_with_a_community.sql

# 0433 (N56.4, 2026-10-06): a corpus speaker keeps its split. One table
# (a digest of the speaker key and its learn/test side, insert-once) and the
# trigger that refuses UPDATE and DELETE; no dependency, so both lanes. After
# 0432, as in the manifest. Twice: apply/reapply idempotency. Its suite:
# tests/test_a_corpus_speaker_keeps_its_split_postgres.py.
hard migrations/a_corpus_speaker_keeps_its_split.sql
hard migrations/a_corpus_speaker_keeps_its_split.sql

# 0434 (N56.4, 2026-10-06): a corpus split survives a TRUNCATE too. A
# statement-level BEFORE TRUNCATE trigger on 0433's table, calling 0433's
# refusing function (row-level triggers do not fire on TRUNCATE); both lanes,
# after 0433, as in the manifest. Twice: apply/reapply idempotency. Its suite:
# tests/test_a_corpus_split_survives_a_truncate_postgres.py.
hard migrations/a_corpus_split_survives_a_truncate.sql
hard migrations/a_corpus_split_survives_a_truncate.sql

# 0435 (N58, 2026-10-07): a corpus import is processed under the founder's
# corpus basis. Its eligibility rule reads v2_sessions.source and the
# import's recordings.session_v2_id / recording_origin, columns production
# has (add_foundation_discriminators.sql, add_admin_import_fields_to_
# recordings.sql) and the narrow copies here omit: added as NULLABLE trailing
# columns, disposable-only. Both lanes, after 0434, as in the manifest.
# Twice: apply/reapply idempotency. Its suite:
# tests/test_a_corpus_import_is_processed_under_the_founders_basis_postgres.py.
psql -q -d "$DB" -c "ALTER TABLE public.v2_sessions
    ADD COLUMN IF NOT EXISTS source text DEFAULT 'interview'" >>"$log" 2>&1
psql -q -d "$DB" -c "ALTER TABLE public.recordings
    ADD COLUMN IF NOT EXISTS session_v2_id uuid,
    ADD COLUMN IF NOT EXISTS recording_origin text" >>"$log" 2>&1
hard migrations/a_corpus_import_is_processed_under_the_founders_basis.sql
hard migrations/a_corpus_import_is_processed_under_the_founders_basis.sql

# 0436 (2026-10-07): a training yes counts the acceptance the account is
# processed under (0412's C1 also reads the principal 0414's resolver returns:
# a guest claimed into the account). Both lanes, after 0435, as in the
# manifest. Twice: apply/reapply idempotency. Its cases are in
# tests/test_training_consent_postgres.py.
hard migrations/a_training_yes_counts_the_acceptance_the_account_is_processed_under.sql
hard migrations/a_training_yes_counts_the_acceptance_the_account_is_processed_under.sql

# 0437 (D-ML-5, 2026-10-07): each served Take keeps its coverage and its
# lane outcomes. One table, no dependency, so both lanes. After 0436, as in
# the manifest. Twice: apply/reapply idempotency. Its suite:
# tests/test_each_served_take_keeps_its_coverage_postgres.py.
hard migrations/each_served_take_keeps_its_coverage.sql
hard migrations/each_served_take_keeps_its_coverage.sql

# 0438 (D-FW-3, 2026-10-07): a signed line is never said twice in a row.
# One table and its picking function, no dependency, so both lanes. After
# 0437, as in the manifest. Twice: apply/reapply idempotency. Its suite:
# tests/test_a_line_is_never_said_twice_in_a_row_postgres.py.
hard migrations/a_line_is_never_said_twice_in_a_row.sql
hard migrations/a_line_is_never_said_twice_in_a_row.sql

# 0439 (D-FW-5, 2026-10-07): new coach feedback waits on the Lounge bubble
# until the walk shows it. One table and two functions; the functions read
# v2_sessions, coach_take_words and exercise_coach_requests at call time,
# which both lanes carry. After 0438, as in the manifest. Twice:
# apply/reapply idempotency. Its suite:
# tests/test_new_coach_feedback_waits_on_the_lounge_bubble_postgres.py.
hard migrations/new_coach_feedback_waits_on_the_lounge_bubble.sql
hard migrations/new_coach_feedback_waits_on_the_lounge_bubble.sql

# 0440 (D-FW-9, 2026-10-07): a speaker may change a judgement; the first
# answer stays. A revision table, its no-edit trigger and the revising
# function. Its foreign key to take_feedback_self_report is added where
# that table is present (released); the narrow lane gets the table and a
# notice. After 0439, as in the manifest. Twice: apply/reapply idempotency.
# Its suite: tests/test_a_speaker_may_change_a_judgement_postgres.py.
hard migrations/a_speaker_may_change_a_judgement.sql
hard migrations/a_speaker_may_change_a_judgement.sql

# 0441 (D-ML-6, V4 B1.1, 2026-10-07): the shadow writer keeps the pick log.
# Re-issues 0431's record_take_feedback_policy_v3_shadow_v3 with the frame
# schema check on 'take-feedback-policy-v3-frame-v6' and the pick_log shape
# checks. Released lane only, like 0431 (its tables live there). After 0440,
# as in the manifest. Twice: apply/reapply idempotency. Its suites:
# tests/test_the_shadow_writer_keeps_the_pick_log_postgres.py and
# tests/test_the_shadow_writer_accepts_the_frame_the_code_builds_postgres.py.
if [ "$LANE" = "released" ]; then
  hard migrations/the_shadow_writer_keeps_the_pick_log.sql
  hard migrations/the_shadow_writer_keeps_the_pick_log.sql
fi

# 0442 (V4 brief 1.7, D-ML-11): answer counts per clip as soft-label data.
# One derived table and the function that rebuilds a clip's row from
# confidence_labels, which both lanes carry; the quorum is untouched. Both
# lanes, after 0441, as in the manifest. Twice: apply/reapply idempotency.
# Its suite: tests/test_answer_counts_per_clip_are_soft_label_data_postgres.py.
# The narrow confidence_labels copy (tests/integration/mlc3_exercise_
# foundation_prerequisites.sql) omits the released columns the function
# below reads (lane, self_report, machine_value, source, confident) and
# keeps the three-value check that version_confidence_rating_instrument_v2
# replaced in production. Added back as NULLABLE trailing columns and the
# released five-value check, as the widen steps above do. Disposable-only.
psql -q -d "$DB" -c "ALTER TABLE public.confidence_labels
    ADD COLUMN IF NOT EXISTS lane text,
    ADD COLUMN IF NOT EXISTS source text,
    ADD COLUMN IF NOT EXISTS self_report boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS machine_value text,
    ADD COLUMN IF NOT EXISTS confident boolean,
    ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now()" >>"$log" 2>&1
psql -q -d "$DB" -c "ALTER TABLE public.confidence_labels
    DROP CONSTRAINT IF EXISTS confidence_labels_value_check,
    DROP CONSTRAINT IF EXISTS ck_confidence_labels_value,
    ADD CONSTRAINT ck_confidence_labels_value CHECK (value IS NULL OR value IN
        ('yes', 'in_between', 'no', 'not_sure', 'audio_unclear', 'neutral'))" >>"$log" 2>&1
hard migrations/answer_counts_per_clip_are_soft_label_data.sql
hard migrations/answer_counts_per_clip_are_soft_label_data.sql

# 0443 (CM2 B, N53.2; Q-B6 A, N62; D-FW-6): a share records the words the
# speaker saw. One nullable column on 0432's take_shares, which both lanes
# carry. Both lanes, after 0442, as in the manifest. Twice: apply/reapply
# idempotency. Its suite: tests/test_a_share_records_the_words_the_speaker_saw_postgres.py.
hard migrations/a_share_records_the_words_the_speaker_saw.sql
hard migrations/a_share_records_the_words_the_speaker_saw.sql

# 0444 (QG12a A, P26b A, N53.4; P26c, N54.1; D-CP-10): a coach is asked to
# listen again, blind. One table and two functions over confidence_labels,
# which both lanes carry. Both lanes, after 0443, as in the manifest. Twice:
# apply/reapply idempotency. Its suite:
# tests/test_a_coach_is_asked_to_listen_again_postgres.py.
hard migrations/a_coach_is_asked_to_listen_again.sql
hard migrations/a_coach_is_asked_to_listen_again.sql

# 0445 (coach panel lock flow 6; Q-B7 A, Q-B12 A; D-CP-4): the coach's
# diagnosis comes first. Two tables (the coach-named errors, the versioned
# diagnoses) and one writer over speaking_error (0332), which both lanes
# carry. Both lanes, after 0444, as in the manifest. Twice: apply/reapply
# idempotency. Its suite: tests/test_the_coach_s_diagnosis_comes_first_postgres.py.
hard migrations/the_coach_s_diagnosis_comes_first.sql
hard migrations/the_coach_s_diagnosis_comes_first.sql

# 0446 (coach panel lock flows 7 and 12; Q-B12 A; D-CP-7): a coach may change
# their answer. The history table, the guard with its one door and the v3
# resolver over exercise_coach_requests (0385, 0402, 0403), which both lanes
# carry. Both lanes, after 0445, as in the manifest. Twice: apply/reapply
# idempotency. Its suite: tests/test_a_coach_may_change_their_answer_postgres.py.
hard migrations/a_coach_may_change_their_answer.sql
hard migrations/a_coach_may_change_their_answer.sql

# 0448 (N12; founder decision tree 2026-10-08, Q3/Q4 YES): a speaker's skip
# keeps an empty receipt. feedback_revisions gets its own guard (0327's
# refusal plus 0379's governed purge wipe, owner rows only), and 0379's wipe
# counts an owner row it could not reach. Both lanes carry 0327 and 0379, so
# both, after 0446 (0447 is not applied by this recipe), as in the manifest.
# Twice: apply/reapply idempotency.
# Its suite: tests/test_a_skip_keeps_an_empty_receipt_postgres.py.
hard migrations/a_skip_keeps_an_empty_receipt.sql
hard migrations/a_skip_keeps_an_empty_receipt.sql
# 0454 (N55, N66.2): practice is part of the service where the active policy
# requires it, and the blind check's written objection. Its functions read
# 0361's consent choices and 0363's purge graph, which only the released lane
# carries. Released lane only, after 0453 (0449 to 0453 are applied by their
# own suites), as in the manifest. Twice: apply/reapply idempotency. Its
# suite: tests/test_practice_is_part_of_the_service_postgres.py.
if [ "$LANE" = "released" ]; then
  hard migrations/practice_is_part_of_the_service.sql
  hard migrations/practice_is_part_of_the_service.sql
fi

# 0455 (door 2, ML-9): a failed export voids its release. One new function
# over 0405's pair_releases and feedback_pairs, applied above; nothing is
# re-issued. Released lane only, where its suite runs; after 0454, as in the
# manifest. Twice: apply/reapply idempotency. Its suite:
# tests/test_a_failed_export_voids_its_release_postgres.py.
if [ "$LANE" = "released" ]; then
  hard migrations/a_failed_export_voids_its_release.sql
  hard migrations/a_failed_export_voids_its_release.sql
fi

# 0456 voids a release at the erasure request: one new void, one for the
# releases holding a project's pairs, and one statement each in
# stop_phase1_learning_v1 (0422), request_project_deletion_v1 (0364),
# start_due_project_deletion_v1 (0422) and confirm_project_deletion_v1
# (0380), all applied above. Released lane only, where its suite runs; after
# 0455, as in the manifest. Twice: apply/reapply idempotency.
if [ "$LANE" = "released" ]; then
  hard migrations/an_erasure_voids_the_released_copies.sql
  hard migrations/an_erasure_voids_the_released_copies.sql
fi

# 0457 (post-merge review of 0451, 0452, 0453): the V4 dark writes keep their
# word. It replaces two functions of 0451 and 0452 and adds triggers on
# 0453's tables, which this recipe does not apply (their suites apply them),
# so it is applied the same way, by its own suite, after them:
# tests/test_the_v4_dark_writes_keep_their_word_postgres.py.

# 0458 (N68, D3): a new training wording retires the old one, in one call.
# The guard on ml_consent_policies (0302, 0373) gets its one door and the
# supersede function calls 0373's configure, which both need. Released lane
# only, where the training suites run; after 0457, as in the manifest.
# Twice: apply/reapply idempotency. Its suite:
# tests/test_a_new_training_wording_retires_the_old_postgres.py.
if [ "$LANE" = "released" ]; then
  hard migrations/a_new_training_wording_retires_the_old.sql
  hard migrations/a_new_training_wording_retires_the_old.sql
fi
# 0459 (3.5, N68): the coach's own words reach doors 2, 3 and 4. Widens the
# surface CHECK of 0405's and 0406's door tables, 0406's promote allowlist
# and alias rows, and adds draft_prompt to the coach request and Take-word
# tables (0385+, 0411), all applied above. Released lane only, where the
# door suites run; after 0457, as in the manifest. Twice: apply/reapply
# idempotency. Its suite: tests/test_the_coach_s_words_reach_the_doors_postgres.py.
if [ "$LANE" = "released" ]; then
  hard migrations/the_coach_s_words_reach_the_doors.sql
  hard migrations/the_coach_s_words_reach_the_doors.sql
fi

# 0473 (founder 2026-10-16): the status read on every app open is one round
# trip. One function that calls resolve_phase1_acquisition_principal_v1
# (0355, 0414) and get_phase1_processing_authorization_v1 (0358, 0422), both
# applied above in both lanes; no table. After 0459, as in the manifest.
# Twice: apply/reapply idempotency. Its cases are in
# tests/test_phase1_processing_postgres.py (TestTheStatusReadsInOneTrip).
hard migrations/status_read_in_one_trip.sql
hard migrations/status_read_in_one_trip.sql

# 0479 (founder 2026-10-20): the status read carries the policy text only
# when it will be shown. Two v2 functions beside 0473's read and 0358's
# status, and the v1 pair re-pointed at them with the text always on; no
# table. Both lanes, after 0473 (0474-0478 touch none of its tables),
# as in the manifest. Twice:
# apply/reapply idempotency. Its cases are in
# tests/test_phase1_processing_postgres.py (TestTheStatusReadsInOneTrip).
hard migrations/the_status_read_carries_the_policy_text_only_when_it_is_shown.sql
hard migrations/the_status_read_carries_the_policy_text_only_when_it_is_shown.sql

# 0485 (founder 2026-10-20): a legacy Take takes its owner from its account.
# One function over 0362's resolve_phase1_purge_subject_graph_v3 (applied
# above in both lanes); no table. Both lanes, after 0479, as in the manifest
# (0484, the voice notebook, is not in this lane).
# Twice: apply/reapply idempotency. Its cases are in
# tests/test_phase1_deletion_completion_postgres.py (TestALegacyTakeTakesItsOwner).
hard migrations/a_legacy_take_takes_its_owner_from_its_account.sql
hard migrations/a_legacy_take_takes_its_owner_from_its_account.sql

# 0487 (founder 2026-10-20): a confidence event without a clip is given up.
# Two nullable columns and a CHECK on 0302's ml_outbox_events, one function,
# and the once-only give-up of events stuck on NoEligibleConfidenceClip; all
# applied above in both lanes. After 0485, as in the manifest (0486, the
# Sunday case, is not in this lane).
# Twice: apply/reapply idempotency. Its cases are in
# tests/test_a_confidence_event_without_a_clip_is_given_up_postgres.py.
hard migrations/a_confidence_event_without_a_clip_is_given_up.sql
hard migrations/a_confidence_event_without_a_clip_is_given_up.sql

# 0497 (Privacy 3.8 sections 7 and 9; N95): a deleted account keeps no way
# to sign in. Three functions over Supabase Auth's tables (completed above
# from tests/integration/supabase_auth_prerequisites.sql) and 0422's
# complete_phase1_account_deletion_v1 re-issued to call the erasure; both
# lanes, after 0487, as in the manifest. Twice: apply/reapply idempotency.
# Its cases are in tests/test_a_deletion_completes_after_seven_days_postgres.py.
hard migrations/a_deleted_account_keeps_no_way_to_sign_in.sql
hard migrations/a_deleted_account_keeps_no_way_to_sign_in.sql

# 0489 (N86, 2026-10-22): the shadow writer accepts frame v7. Re-issues
# 0441's record_take_feedback_policy_v3_shadow_v3 with the frame schema check
# on 'take-feedback-policy-v3-frame-v7'. Released lane only, like 0441 (its
# tables live there). After 0487, as in the manifest (0488 is not in this
# lane). Twice: apply/reapply idempotency. Its suites:
# tests/test_the_shadow_writer_accepts_the_frame_the_code_builds_postgres.py
# and tests/test_a_take_draws_its_random_moments_postgres.py.
if [ "$LANE" = "released" ]; then
  hard migrations/the_shadow_writer_accepts_frame_v7.sql
  hard migrations/the_shadow_writer_accepts_frame_v7.sql
fi

# G-6 part 2 (audit 2026-09-22). The narrow snippets copy carries no
# `metrics`, the column production stamps the delivery-signal read into and
# the confidence frame factory reads. Released lane only, a NULLABLE trailing
# column as the widen files add them; no released file creates it because
# `snippets` predates the migrations directory.
if [ "$LANE" = "released" ]; then
  psql -q -d "$DB" -c "ALTER TABLE public.snippets ADD COLUMN IF NOT EXISTS metrics JSONB" >>"$log" 2>&1
fi

# 0516 (N528, N563, N566): the model launchpad's tables and its ring row.
# Both lanes, last, as in the manifest. Twice: apply/reapply idempotency. Its
# cases are in tests/test_a_person_can_teach_and_start_ai_models_postgres.py.
hard migrations/a_person_can_teach_and_start_ai_models.sql
hard migrations/a_person_can_teach_and_start_ai_models.sql
# 0520 (N566, MOD-02): a model keeps its setup; a Take's moment goes into a
# model once. After 0516, twice. Its cases are in
# tests/test_a_model_keeps_its_setup_postgres.py.
hard migrations/a_model_keeps_its_setup.sql
hard migrations/a_model_keeps_its_setup.sql

# 0521 (N528, N531, N566, N577, N583): a model's API and its money. Both lanes,
# after 0520, twice. Its cases are in
# tests/test_a_business_can_buy_a_model_s_answers_postgres.py.
hard migrations/a_business_can_buy_a_model_s_answers.sql
hard migrations/a_business_can_buy_a_model_s_answers.sql

# 0522 (N615, N616): a model learns from its settled examples: kept vectors,
# a version's head and lineage, and the retrain mark a deleted example sets.
# Both lanes, after 0521, twice. Its cases are in
# tests/test_a_model_learns_from_its_settled_examples_postgres.py.
hard migrations/a_model_learns_from_its_settled_examples.sql
hard migrations/a_model_learns_from_its_settled_examples.sql

# 0523 (N615 item 3): a paid answer is charged once, within its limit: the
# charges, the reserve function under the key's row lock, and the sweep's
# turn. Both lanes, after 0522, twice. Its cases are in
# tests/test_a_paid_answer_is_charged_once_within_its_limit_postgres.py.
hard migrations/a_paid_answer_is_charged_once_within_its_limit.sql
hard migrations/a_paid_answer_is_charged_once_within_its_limit.sql

if [ "$LANE" = "released" ]; then
  # The narrow prerequisite notes table omits this released 0003 column.
  psql -q -d "$DB" -v ON_ERROR_STOP=1 -c "ALTER TABLE public.user_arc_ideal_notes ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now()" >>"$log" 2>&1
  hard migrations/ideal_text_save_refreshes_stale_enrollment.sql
  hard migrations/owner_edits_use_current_processing_authority.sql
  hard migrations/owner_edits_use_current_processing_authority.sql
  # N729 reads these columns from real Takes and their recordings.
  # The small historical shape in the rehearsal omits them.
  psql -q -d "$DB" -v ON_ERROR_STOP=1 -c "ALTER TABLE public.v2_sessions ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();
    ALTER TABLE public.recordings ADD COLUMN IF NOT EXISTS user_id uuid;
    GRANT SELECT ON public.recordings, public.v2_sessions TO service_role" >>"$log" 2>&1 || exit 1
  hard migrations/a_real_take_keeps_an_exact_blind_review.sql
  hard migrations/a_real_take_keeps_an_exact_blind_review.sql
  # 0551: a founder's label on a trembling moment stays with the Take.
  # Released lane only, after 0542, twice: apply/reapply idempotency.
  # Its cases are in tests/test_ai_page.py and
  # tests/test_real_take_reviews_postgres.py.
  hard migrations/an_ai_page_label_stays_with_its_take.sql
  hard migrations/an_ai_page_label_stays_with_its_take.sql
  # 0552: an official Take keeps the speaker's normal. The voice reference
  # table has to exist first; the function reads its row type. Released lane
  # only, after 0551, twice: apply/reapply idempotency. A purge frozen before
  # these tables finishes in tests/test_real_take_reviews_postgres.py.
  hard migrations/a_speaker_keeps_their_vv_baseline.sql
  hard migrations/a_speaker_keeps_their_vv_baseline.sql
  hard migrations/a_take_keeps_the_speakers_normal.sql
  hard migrations/a_take_keeps_the_speakers_normal.sql
  # 0553: a cause suggestion stays with its trembling moment. Released lane
  # only, after 0552, twice: apply/reapply idempotency. A purge frozen
  # before this table finishes in tests/test_real_take_reviews_postgres.py.
  hard migrations/a_cause_pick_stays_with_its_moment.sql
  hard migrations/a_cause_pick_stays_with_its_moment.sql
  # 0555: one written support for a trembling spot, its drafts and the
  # cards accepted unchanged. Released lane only, after 0553, twice:
  # apply/reapply idempotency. A purge frozen before these tables finishes
  # in tests/test_real_take_reviews_postgres.py.
  hard migrations/a_tremble_support_is_one_per_take.sql
  hard migrations/a_tremble_support_is_one_per_take.sql
  # 0556: keep the original position when a reviewed moment reopens.
  hard migrations/an_ai_page_moment_keeps_its_place.sql
  hard migrations/an_ai_page_moment_keeps_its_place.sql
  # 0557: the latest decision covers both a private skip and a later correction.
  hard migrations/a_skipped_moment_is_listen_only.sql
  hard migrations/a_skipped_moment_is_listen_only.sql
  hard migrations/a_review_keeps_each_fragment.sql
  hard migrations/a_review_keeps_each_fragment.sql
  # 0559: the current review includes only the winning label's fragments.
  hard migrations/ai_page_fragment_comments.sql
  hard migrations/ai_page_fragment_comments.sql
  # 0545: a project deletion finds its Takes by their arc as text. Redefines
  # 0380's resolve_phase1_purge_project_graph_v1 and 0456's
  # void_project_pair_releases_v1, comparing arc_id::text. Released lane
  # only, as 0456. Twice: apply/reapply idempotency. Its case is in
  # tests/test_project_deletion_postgres.py (TestProductionArcIsAUuid), which
  # gives arc_id production's UUID type inside a transaction it rolls back.
  hard migrations/a_project_deletion_finds_its_takes_by_their_arc_as_text.sql
  hard migrations/a_project_deletion_finds_its_takes_by_their_arc_as_text.sql
fi

echo "Built $DB ($ok released migrations applied, $skipped fixture files)"
echo "  export CONFIDENT_MOMENT_REHEARSAL_DSN=postgresql://$PGUSER@$PGHOST:$PGPORT/$DB"
rm -f "$log"

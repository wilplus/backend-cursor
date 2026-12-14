#!/usr/bin/env bash
#
# rehearsal_tier.sh — run the tests/*_postgres.py suites against a DISPOSABLE
# local PostgreSQL that this script builds and destroys.
#
# WHY THIS EXISTS (audit Q-T2, founder decision 2026-09-14). Ten test modules
# only run against a database; each gates itself on its own *_REHEARSAL_DSN and,
# with the variable unset, reported ~260 cases as SKIPPED on every run — "ran,
# chose not to" when the truth was "never runnable here". conftest.py now
# DESELECTS them by default and reports them as NOT RUN; this script is the one
# documented way to run them, and scripts/local_ci.sh calls it when a change
# touches a migration or an MLC-3 storage path (the trigger is the change, not
# discipline).
#
# WHAT IT BUILDS. One throwaway cluster on a Unix socket under /tmp/willab-*
# (the fixtures refuse any other host), one template database built by the
# checked-in recipe tests/integration/confident_moment_rehearsal.sh (narrow
# lane: every prerequisites file, then every released migration from MLC-2
# through 0327, applied twice for idempotency), then one CLONE of that
# template per lane, named with the prefix each suite's fixture demands:
#
#   willab_m33_*                MLC3_REHEARSAL_DSN                dark assignments, N1, RPQ
#   willab_service_*            MLC3_FIRST_CLIENT_REHEARSAL_DSN   First-Client Service D2
#   willab_d3_*                 COACH_GUIDANCE_REHEARSAL_DSN      Coach Guidance D3, inline authoring D5
#   willab_ga_*  (as TEMPLATE)  MLC3_GENERAL_USER_REHEARSAL_DSN   General-User Service D4 (clones per test)
#   willab_confident_moment_*   CONFIDENT_MOMENT_REHEARSAL_DSN    Confident Moment coaching bundle
#
# Nothing here touches a real environment: no network listener, no real
# credentials, the cluster lives under mktemp and is removed on exit.
#
#   scripts/rehearsal_tier.sh             build, run every suite, tear down
#   scripts/rehearsal_tier.sh --keep      leave the cluster up and print the DSNs
#   scripts/rehearsal_tier.sh --dry-run   print what would run, build nothing
#
# Exit 0: every rehearsal module ran and passed. Anything else: the tier did
# not run to green, and local_ci.sh treats that as RED when the tier is
# required.

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 2

KEEP=0; DRY=0; BUILD_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --keep)       KEEP=1 ;;
    --dry-run)    DRY=1 ;;
    --build-only) BUILD_ONLY=1; KEEP=1 ;;
    -h|--help) sed -n '2,40p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

PY="${REHEARSAL_PYTHON:-$REPO/.venv-ci/bin/python}"
[ -x "$PY" ] || PY="$(command -v python3)"
PG_BIN="${PG_BIN:-}"
if [ -z "$PG_BIN" ]; then
  for d in /usr/lib/postgresql/*/bin /opt/homebrew/opt/postgresql@16/bin /usr/local/pgsql/bin; do
    [ -x "$d/initdb" ] && PG_BIN="$d"
  done
fi
if [ -z "$PG_BIN" ] || [ ! -x "$PG_BIN/initdb" ]; then
  echo "rehearsal tier: no PostgreSQL server binaries found (initdb). Install postgresql-16 or set PG_BIN." >&2
  exit 2
fi
export PATH="$PG_BIN:$PATH"
PORT="${REHEARSAL_PGPORT:-55432}"

# PostgreSQL refuses to run as root; on a root shell delegate the server
# processes to the postgres system user (present wherever the server package
# is installed). Everything else runs as the caller.
# AS_PG and WALLCLOCK may be empty, so they expand as ${X[@]+"${X[@]}"}:
# macOS's /bin/bash is 3.2, where "${X[@]}" of an empty array under `set -u`
# is an "unbound variable" error and the tier died before initdb.
AS_PG=()
if [ "$(id -u)" = 0 ]; then
  id postgres >/dev/null 2>&1 || { echo "rehearsal tier: running as root and no 'postgres' user to delegate to" >&2; exit 2; }
  AS_PG=(runuser -u postgres --)
fi

MODULES=$(ls tests/test_*_postgres.py tests/test_confident_moment_production_fixtures.py | sort)
if [ "$DRY" = 1 ]; then
  echo "rehearsal tier would build a cluster with $PG_BIN and run:"
  for m in $MODULES; do echo "  $m"; done
  exit 0
fi

SOCK="$(mktemp -d /tmp/willab-rehearsal.XXXXXX)"   # fixtures require /tmp/willab-*
DATA="$SOCK/data"; LOG="$SOCK/postgres.log"
[ ${#AS_PG[@]} -gt 0 ] && chown postgres "$SOCK"

teardown() {
  if [ "$KEEP" = 1 ]; then
    echo "cluster kept at $SOCK (stop with: ${AS_PG[*]:+${AS_PG[*]} }$PG_BIN/pg_ctl -D $DATA stop)"
    return
  fi
  ${AS_PG[@]+"${AS_PG[@]}"} "$PG_BIN/pg_ctl" -D "$DATA" -m fast -w stop >/dev/null 2>&1 || true
  rm -rf "$SOCK"
}
trap teardown EXIT

echo "→ rehearsal tier: disposable cluster at $SOCK (port $PORT, socket only)"
${AS_PG[@]+"${AS_PG[@]}"} "$PG_BIN/initdb" -D "$DATA" -U postgres --auth=trust -E UTF8 --locale=C >"$SOCK/initdb.log" 2>&1 \
  || { echo "initdb failed:" >&2; tail -20 "$SOCK/initdb.log" >&2; exit 1; }
${AS_PG[@]+"${AS_PG[@]}"} "$PG_BIN/pg_ctl" -D "$DATA" -l "$LOG" -w \
  -o "-c listen_addresses='' -c unix_socket_directories=$SOCK -c port=$PORT -c fsync=off -c synchronous_commit=off -c full_page_writes=off" start >/dev/null 2>&1 \
  || { echo "postgres failed to start:" >&2; tail -20 "$LOG" >&2; exit 1; }

export PGHOST="$SOCK" PGPORT="$PORT" PGUSER=postgres
dsn() { echo "postgresql://postgres@/$1?host=$SOCK&port=$PORT"; }

# ── Lanes ─────────────────────────────────────────────────────────────────────
# Each suite was written against the migration chain AS IT STOOD at its own
# slice; later migrations install triggers its fixture helpers trip. So lanes
# are checkpoints of one chain, not clones of the final schema. Every recipe
# below was verified by execution on 2026-09-14 (docs/REHEARSAL-TIER.md).
PSQL=(psql -X -q -v ON_ERROR_STOP=1)
sql_file() {  # sql_file <db> <file>   (released files apply twice: idempotency)
  "${PSQL[@]}" -d "$1" -f "$2" >"$SOCK/apply.log" 2>&1 \
    || { echo "  FAILED applying $2 to $1:" >&2; grep -m3 ERROR "$SOCK/apply.log" >&2; exit 1; }
}
clone() { "${PSQL[@]}" -d postgres -c "CREATE DATABASE \"$1\" TEMPLATE \"$2\"" >/dev/null \
    || { echo "  clone $1 failed" >&2; exit 1; }; }

echo "→ building the MLC-3 chain (assignment prerequisites → 0313 → 0314 → 0317 → RPQ prerequisites → 0318–0321)"
CHAIN=willab_m33_chain
"${PSQL[@]}" -d postgres -c "CREATE DATABASE $CHAIN" >/dev/null
sql_file $CHAIN tests/integration/mlc3_assignment_prerequisites.sql
for m in add_mlc3_exercise_dark_foundation add_mlc3_dark_assignment_frames add_mlc3_n1_source_pattern_provenance; do
  sql_file $CHAIN migrations/$m.sql; sql_file $CHAIN migrations/$m.sql
done
sql_file $CHAIN tests/integration/rpq_restoration_prerequisites.sql
for m in add_feedback_v3_serving_restoration add_mlc3_practice_foundation_restoration \
         add_mlc3_fresh_offer_and_paired_review_restoration add_rooting_phrase_qualification_v1; do
  sql_file $CHAIN migrations/$m.sql; sql_file $CHAIN migrations/$m.sql
done
clone willab_m33_rehearsal $CHAIN                       # dark assignments, N1, RPQ
sql_file $CHAIN migrations/add_coach_guidance_delivery_d3.sql
sql_file $CHAIN migrations/add_coach_guidance_delivery_d3.sql
clone willab_d3_rehearsal $CHAIN                        # Coach Guidance D3
sql_file $CHAIN migrations/add_mlc3_first_client_service_d2.sql
sql_file $CHAIN migrations/add_mlc3_first_client_service_d2.sql
clone willab_service_rehearsal $CHAIN                   # First-Client Service D2

echo "→ building the Confident Moment lanes via tests/integration/confident_moment_rehearsal.sh"
# Two checkpoints are cut from the narrow build (the recipe's
# CONFIDENT_MOMENT_CHECKPOINTS hook; docs/REHEARSAL-TIER-PENDING-LANE-RECIPES.md):
#   narrow,   right after 0324 → D5 blind audio
#   narrow,   right after 0326 add_mlc3_general_user_service_d4.sql         → D4 template
# The released build used to be cut right after 0325 for the founder-canary
# readiness lane; that lane went with the MLC-3 service loop (founder
# 2026-09-30, L8; contract 66). The D4 suite does not run on the finished
# chain: D5/D4 helpers trip triggers installed after their own slice.
CKPT_narrow="add_mlc3_coach_inline_exercise_authoring_d5.sql=willab_confident_moment_narrow_0324 add_mlc3_general_user_service_d4.sql=willab_confident_moment_narrow_0326"
CKPT_released=""   # no cut: the only clone of released @0325 was the retired canary lane
for lane in narrow released; do
  ck="CKPT_$lane"
  if ! CONFIDENT_MOMENT_PGHOST="$SOCK" CONFIDENT_MOMENT_PGPORT="$PORT" CONFIDENT_MOMENT_PGUSER=postgres \
       CONFIDENT_MOMENT_CHECKPOINTS="${!ck}" \
       bash tests/integration/confident_moment_rehearsal.sh "$lane" "willab_confident_moment_$lane" >"$SOCK/$lane.log" 2>&1; then
    echo "  $lane lane FAILED:" >&2; tail -20 "$SOCK/$lane.log" >&2; exit 1
  fi
  grep -E "^Built|^  checkpoint" "$SOCK/$lane.log" | sed 's/^/  /'
done

# N729 exercises current processing and training consent together. Keep the
# released schema before other suites rotate the active policy or erase data.
clone willab_confident_moment_real_take_review willab_confident_moment_released
clone willab_confident_moment_tremble_fit willab_confident_moment_released
clone willab_confident_moment_upload_speakers willab_confident_moment_released

# N751 uses the released authorization paths and a private example on the
# practice row. Install just this lane's full practice-write shape.
VOXTRAL=willab_confident_moment_voxtral
clone "$VOXTRAL" willab_confident_moment_released
"${PSQL[@]}" -d "$VOXTRAL" -c "
  ALTER TABLE public.snippets ADD COLUMN IF NOT EXISTS user_id uuid;
  ALTER TABLE public.confident_voice_practice
    ALTER COLUMN id SET DEFAULT gen_random_uuid(),
    ADD COLUMN IF NOT EXISTS kind text,
    ADD COLUMN IF NOT EXISTS exercise_id text,
    ADD COLUMN IF NOT EXISTS exercise_version integer,
    ADD COLUMN IF NOT EXISTS exercise_snapshot jsonb,
    ADD COLUMN IF NOT EXISTS slide_index integer,
    ADD COLUMN IF NOT EXISTS paragraph_index integer,
    ADD COLUMN IF NOT EXISTS evidence_span jsonb,
    ADD COLUMN IF NOT EXISTS exact_passage text,
    ADD COLUMN IF NOT EXISTS original_audio_ref text,
    ADD COLUMN IF NOT EXISTS original_start_offset_ms integer,
    ADD COLUMN IF NOT EXISTS original_duration_ms integer,
    ADD COLUMN IF NOT EXISTS original_user_answer text;
  CREATE UNIQUE INDEX rehearsal_voxtral_practice_scope ON public.confident_voice_practice(take_session_id, snippet_id);
" >"$SOCK/voxtral.log" 2>&1 || { tail -12 "$SOCK/voxtral.log" >&2; exit 1; }
sql_file "$VOXTRAL" migrations/the_ai_version_of_your_voice_in_practice.sql
sql_file "$VOXTRAL" migrations/a_take_fragment_keeps_one_voxtral_example.sql
sql_file "$VOXTRAL" migrations/a_take_fragment_keeps_one_voxtral_example.sql

FOUNDER_CHAT=willab_confident_moment_founder_chat
clone "$FOUNDER_CHAT" willab_confident_moment_released
sql_file "$FOUNDER_CHAT" migrations/a_founder_chat_keeps_exact_clip_evidence.sql
sql_file "$FOUNDER_CHAT" migrations/a_founder_chat_keeps_exact_clip_evidence.sql

# The founder-canary readiness lane (a clone of released @0325 with two
# purposes made operational) was retired with the MLC-3 service loop
# (founder 2026-09-30, L8; contract 66): its checker and its suite are gone.

# D4: narrow @0326 as the TEMPLATE the suite clones per test, plus the two
# relaxations its fixture helpers need: a default on ml_judgments.id, and the
# MLC-2 / phase-1 append-only guards disabled. The suite asserts nothing about
# immutability (none of "append-only", "append_only", "immutable" occurs in
# it); those guards are exercised by the MLC-2 suites in their own lane, and
# tests/test_mlc3_first_client_service_postgres.py already relaxes them the
# same way in _age_authorization_checks. Disposable-only.
relax_append_only() {  # relax_append_only <db>
  "${PSQL[@]}" -d "$1" \
    -c "ALTER TABLE public.ml_judgments ALTER COLUMN id SET DEFAULT gen_random_uuid()" \
    -c "DO \$\$ DECLARE r record; BEGIN
          FOR r IN SELECT t.tgrelid::regclass AS rel, t.tgname
                     FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
                    WHERE NOT t.tgisinternal
                      AND p.proname IN ('reject_mlc2_immutable_mutation',
                                        'reject_phase1_immutable_mutation')
          LOOP EXECUTE format('ALTER TABLE %s DISABLE TRIGGER %I', r.rel, r.tgname); END LOOP;
        END \$\$" >"$SOCK/apply.log" 2>&1 \
    || { echo "  relaxations on $1 failed:" >&2; grep -m3 ERROR "$SOCK/apply.log" >&2; exit 1; }
}
clone willab_d3_d5 willab_confident_moment_narrow_0324
clone willab_ga_template willab_confident_moment_narrow_0326
relax_append_only willab_ga_template

# take-rewrite: "the owner edits a Paragraph, then Take 2 rewrites the Slide"
# (B1-5; contract 8, 9, 14, 16). A clone of the narrow lane, because the one
# owner-edit writer (compare_and_set_user_ideal_edit_v1) needs the coaching
# bundle's projection context, whose helpers are narrow-shaped; then the
# later-Take chain no lane carried: the review lifecycle, the version table,
# finalize v2 and the Slide's helper words. The narrow copies of
# coach_arc_ideal_text and user_arc_ideal_notes lack three released columns
# (0013's approved_at/updated_by, the notes' updated_at); they are added back
# as the released files define them, as the recipe's widen step does. Cloned
# before any lane runs, so no suite's rows are in it.
echo "→ building the take-rewrite lane (narrow → Ideal Text save and rewrite repairs)"
TAKE2=willab_confident_moment_take2
clone $TAKE2 willab_confident_moment_narrow
"${PSQL[@]}" -d $TAKE2 \
  -c "ALTER TABLE public.coach_arc_ideal_text ADD COLUMN IF NOT EXISTS approved_at TIMESTAMPTZ NULL, ADD COLUMN IF NOT EXISTS updated_by UUID NULL" \
  -c "ALTER TABLE public.user_arc_ideal_notes ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now()" >/dev/null \
  || { echo "  take-rewrite columns failed" >&2; exit 1; }
for m in add_ideal_text_auto_copy add_ideal_text_versioning add_ideal_text_versions \
         add_user_ideal_edit add_coach_arc_ideal_text_document add_take_review_lifecycle \
         helper_words_belong_to_the_slide every_take_rewrites_the_slides_it_spoke \
         helper_words_keep_a_history ideal_text_save_refreshes_stale_enrollment; do
  sql_file $TAKE2 migrations/$m.sql; sql_file $TAKE2 migrations/$m.sql
done

# freeze: the two functions that decide whether a speaker's judgement is
# ACCEPTED — claim_ideal_text_feedback_set_v1 (what was served) and
# record_take_feedback_response_v1 (was this item served). No lane installed
# either, so the tier ran green while testing none of the path the founder was
# blocked on, and three merges argued about it from reading alone. Its own
# chain, not a clone: these migrations predate the MLC-3 fork and the lanes
# above carry triggers they never expected.
echo "→ building the freeze/answer chain (prerequisites → 0308 → 0310 → 0333 → 0339 → 0346 → 0347 → 0349)"
FREEZE=willab_freeze_rehearsal
"${PSQL[@]}" -d postgres -c "CREATE DATABASE $FREEZE" >/dev/null
sql_file $FREEZE tests/integration/take_feedback_freeze_prerequisites.sql
for m in add_take_review_lifecycle add_feedback_manager_and_part_commits \
         add_atomic_take_feedback_response add_acknowledged_praise_response \
         answer_a_v3_item_against_the_freeze_that_served_it \
         the_frozen_set_records_the_policy_that_served \
         the_exposure_record_takes_the_v3_selection \
         a_guest_take_claims_its_feedback_set; do
  sql_file $FREEZE migrations/$m.sql; sql_file $FREEZE migrations/$m.sql
done

# bake: the stored bookmark set and the rule that decides whether it is still
# true. 0345 shipped that rule with no lane at all, and the two writers it
# forgot (both answer routes) went unnoticed until the founder's bookmarks
# came back after a reload on an item he had already judged. Its own chain
# from the core-snapshot prerequisites, because the bake binds to a published
# snapshot and to nothing else in the MLC-3 fork. The coach's request chain
# (0385, 0397, 0402, 0403, 0408) is applied as released, not copied narrow: it
# needs only the three roles, and 0428 makes the rule read what the coach
# writes, so the suite's coach answers and shares go through the real writers.
# The same chain's 0408 lays down `moment_events`, whose skips the rule reads
# since the_bake_knows_about_skips_and_practice; the practice table it reads
# is a narrow copy in the bake prerequisites (its released chain needs the
# snippets and the exercise library).
echo "→ building the bake chain (core-snapshot prerequisites → 0290 → bake prerequisites → 0345 → 0351 → coach requests 0385–0408 → 0428 → skips and practice)"
BAKE=willab_bake_rehearsal
"${PSQL[@]}" -d postgres -c "CREATE DATABASE $BAKE" >/dev/null
sql_file $BAKE tests/integration/ideal_text_core_snapshot_prerequisites.sql
sql_file $BAKE tests/integration/ideal_text_feedback_bake_prerequisites.sql
for m in add_ideal_text_core_snapshot fix_ideal_text_core_pgcrypto_search_path \
         add_ideal_text_feedback_bake \
         the_bake_knows_about_answers_and_its_own_start \
         a_coach_hears_when_nothing_fits every_judgement_reaches_the_coach \
         a_coach_answers_in_words_too a_word_for_this_take \
         a_moment_opens_before_it_is_judged \
         the_bake_knows_about_the_coach \
         the_bake_knows_about_skips_and_practice; do
  sql_file $BAKE migrations/$m.sql; sql_file $BAKE migrations/$m.sql
done

# model-gate: the table a promoted model name lands in, and the trigger that
# decides whether it may land at all. Its own two-file chain because
# `runtime_config` predates every fork above it (0051) and the guard needs
# nothing else — no fixture, no principal, no take. What it proves is the
# thing a Python test cannot: that the DATABASE refuses the write, which is
# the half of LEGACY-1 a psql session holding the service-role key can reach.
echo "→ building the model-gate chain (0051 → 0352)"
MODELGATE=willab_model_gate_rehearsal
"${PSQL[@]}" -d postgres -c "CREATE DATABASE $MODELGATE" >/dev/null
for role in anon authenticated service_role; do
  "${PSQL[@]}" -d "$MODELGATE" \
    -c "DO \$\$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='$role') THEN CREATE ROLE $role NOLOGIN; END IF; END \$\$" >/dev/null
done
for m in add_runtime_model_config guard_runtime_config_model_keys; do
  sql_file $MODELGATE migrations/$m.sql; sql_file $MODELGATE migrations/$m.sql
done

"${PSQL[@]}" -d postgres -c "CREATE DATABASE willab_experiment_baseline_rehearsal" >/dev/null
"${PSQL[@]}" -d postgres -c "CREATE DATABASE willab_vv_warmup_rehearsal" >/dev/null
# direct database (N787): an empty database; the suite builds its own schema.
"${PSQL[@]}" -d postgres -c "CREATE DATABASE willab_direct_db_rehearsal" >/dev/null

# lane name | DSN variable | database | modules
CHAT=willab_iphone_chat_rehearsal
"${PSQL[@]}" -d postgres -c "CREATE DATABASE $CHAT" >/dev/null || exit 1
sql_file $CHAT tests/integration/iphone_chat_prerequisites.sql
for m in an_untouched_chat_reopens_once a_person_searches_their_chat_messages; do
  sql_file $CHAT migrations/$m.sql; sql_file $CHAT migrations/$m.sql
done

LANES=(
  "iphone-chat|IPHONE_CHAT_REHEARSAL_DSN|willab_iphone_chat_rehearsal|tests/test_iphone_chat_drafts_postgres.py"
  "voice warm-up|VV_WARMUP_REHEARSAL_DSN|willab_vv_warmup_rehearsal|tests/test_vv_warmup_postgres.py"
  "d5|COACH_GUIDANCE_REHEARSAL_DSN|willab_d3_d5|tests/test_mlc3_coach_inline_authoring_d5_postgres.py"
  "owner-edit authority|CONFIDENT_MOMENT_REHEARSAL_DSN|willab_confident_moment_released|tests/test_owner_edits_use_current_processing_authority_postgres.py"
  "m33|MLC3_REHEARSAL_DSN|willab_m33_rehearsal|tests/test_mlc3_dark_assignments_postgres.py tests/test_mlc3_n1_source_pattern_postgres.py tests/test_rooting_phrase_qualification_postgres.py"
  "d3|COACH_GUIDANCE_REHEARSAL_DSN|willab_d3_rehearsal|tests/test_coach_guidance_delivery_d3_postgres.py"
  "service|MLC3_FIRST_CLIENT_REHEARSAL_DSN|willab_service_rehearsal|tests/test_mlc3_first_client_service_postgres.py"
  "tremble fit|CONFIDENT_MOMENT_REHEARSAL_DSN|willab_confident_moment_tremble_fit|tests/test_tremble_fit_postgres.py"
  "upload speakers|CONFIDENT_MOMENT_REHEARSAL_DSN|willab_confident_moment_upload_speakers|tests/test_ai_upload_speakers_postgres.py"
  "real Take reviews|CONFIDENT_MOMENT_REHEARSAL_DSN|willab_confident_moment_real_take_review|tests/test_real_take_reviews_postgres.py"
  "Voxtral fragment|CONFIDENT_MOMENT_REHEARSAL_DSN|willab_confident_moment_voxtral|tests/test_fragment_voxtral_postgres.py"
  "founder clip chat|CONFIDENT_MOMENT_REHEARSAL_DSN|willab_confident_moment_founder_chat|tests/test_founder_clip_chat_postgres.py"
  "confident-moment narrow|CONFIDENT_MOMENT_REHEARSAL_DSN|willab_confident_moment_narrow|tests/test_confident_moment_coaching_bundle_postgres.py"
  "confident-moment released|CONFIDENT_MOMENT_REHEARSAL_DSN|willab_confident_moment_released|tests/test_confident_moment_production_fixtures.py tests/test_d11_writer_markers_installed_postgres.py tests/test_phase1_deletion_completion_postgres.py tests/test_phase1_processing_postgres.py tests/test_optional_consent_postgres.py tests/test_reacceptance_signal_postgres.py tests/test_consent_choices_postgres.py tests/test_account_deletion_starts_postgres.py tests/test_practice_without_the_tick_postgres.py tests/test_bundled_era_erasure_postgres.py tests/test_project_deletion_postgres.py tests/test_take_purge_postgres.py tests/test_exercise_assignment_postgres.py tests/test_exercise_match_trace_postgres.py tests/test_exercise_coach_requests_postgres.py tests/test_coach_answers_in_words_postgres.py tests/test_verbal_cue_shadow_postgres.py tests/test_exercise_exposure_postgres.py tests/test_coach_answers_five_ways_postgres.py tests/test_training_consent_postgres.py tests/test_training_corpus_postgres.py tests/test_training_corpus_purge_postgres.py tests/test_old_consent_ignores_training_postgres.py tests/test_purge_scope_postgres.py tests/test_real_take_record_purge_postgres.py tests/test_project_purge_postgres.py tests/test_take_names_its_recording_postgres.py tests/test_canonical_tables_are_rpc_only_postgres.py tests/test_mlc2_confidence_end_to_end_postgres.py tests/test_a_confidence_event_without_a_clip_is_given_up_postgres.py tests/test_rings_postgres.py tests/test_a_coach_pick_counts_postgres.py tests/test_exercise_versions_postgres.py tests/test_the_ledger_keeps_its_weeks_postgres.py tests/test_a_pair_remembers_the_yes_postgres.py tests/test_a_model_learns_only_from_the_yes_postgres.py tests/test_a_moment_opens_before_it_is_judged_postgres.py tests/test_a_moment_may_be_lent_an_ear_postgres.py tests/test_v3_reaches_every_speaker_postgres.py tests/test_a_take_rewrite_is_a_paragraph_revision_postgres.py tests/test_an_attempt_after_the_third_saves_postgres.py tests/test_a_deletion_completes_after_seven_days_postgres.py tests/test_retention_cleaner_postgres.py tests/test_product_records_purge_postgres.py tests/test_the_chain_hears_the_training_yes_postgres.py tests/test_the_shadow_writer_accepts_the_frame_the_code_builds_postgres.py tests/test_a_take_may_be_shared_with_a_community_postgres.py tests/test_a_corpus_speaker_keeps_its_split_postgres.py tests/test_a_corpus_split_survives_a_truncate_postgres.py tests/test_a_corpus_import_is_processed_under_the_founders_basis_postgres.py tests/test_each_served_take_keeps_its_coverage_postgres.py tests/test_new_coach_feedback_waits_on_the_lounge_bubble_postgres.py tests/test_a_speaker_may_change_a_judgement_postgres.py tests/test_answer_counts_per_clip_are_soft_label_data_postgres.py tests/test_a_coach_is_asked_to_listen_again_postgres.py tests/test_the_coach_s_diagnosis_comes_first_postgres.py tests/test_a_coach_may_change_their_answer_postgres.py tests/test_a_take_draws_its_random_moments_postgres.py tests/test_a_skip_keeps_an_empty_receipt_postgres.py tests/test_a_practise_try_is_read_fast_postgres.py tests/test_v4_asks_coaches_two_blind_questions_postgres.py tests/test_practice_is_part_of_the_service_postgres.py tests/test_a_failed_export_voids_its_release_postgres.py tests/test_an_erasure_voids_the_released_copies_postgres.py tests/test_a_new_training_wording_retires_the_old_postgres.py tests/test_the_coach_s_words_reach_the_doors_postgres.py tests/test_blind_coach_evidence_postgres.py tests/test_token_charge_postgres.py tests/test_a_person_can_teach_and_start_ai_models_postgres.py tests/test_a_model_keeps_its_setup_postgres.py tests/test_a_business_can_buy_a_model_s_answers_postgres.py tests/test_a_model_learns_from_its_settled_examples_postgres.py tests/test_a_paid_answer_is_charged_once_within_its_limit_postgres.py"
  "d4|MLC3_GENERAL_USER_REHEARSAL_DSN|willab_ga_template|tests/test_mlc3_general_user_service_d4_postgres.py"
  "take-rewrite|CONFIDENT_MOMENT_REHEARSAL_DSN|willab_confident_moment_take2|tests/test_take_two_rewrites_an_edited_slide_postgres.py"
  "freeze|TAKE_FEEDBACK_FREEZE_REHEARSAL_DSN|willab_freeze_rehearsal|tests/test_take_feedback_freeze_postgres.py"
  "model-gate|RUNTIME_MODEL_GATE_REHEARSAL_DSN|willab_model_gate_rehearsal|tests/test_runtime_config_model_guard_postgres.py"
  "direct database|DIRECT_DB_REHEARSAL_DSN|willab_direct_db_rehearsal|tests/test_the_direct_path_answers_as_postgrest_postgres.py"
)
if [ "$KEEP" = 1 ]; then
  for lane in "${LANES[@]}"; do IFS='|' read -r _ var db _ <<<"$lane"; echo "export $var='$(dsn "$db")'"; done
fi

if [ "$BUILD_ONLY" = 1 ]; then
  echo "built only (--build-only); cluster kept at $SOCK"
  exit 0
fi

# ── Run the tier, one pytest invocation per lane (two lanes share a DSN name,
#    and each suite must see only its own database). ─────────────────────────
echo "→ running the rehearsal lanes"
# Every lane gets a wall clock. The suites race real connections, and a race
# test that deadlocks itself (seen once in three runs on 2026-09-14: the
# coaching-bundle suite's render/withdrawal ordering test, holding a render
# transaction open while joining the thread it blocks) otherwise stalls the
# tier — and the CI job — forever. The slowest lane runs ~40 s; 900 s is a
# hang, not a slow machine. Override with REHEARSAL_LANE_TIMEOUT=<seconds>.
LANE_TIMEOUT="${REHEARSAL_LANE_TIMEOUT:-900}"
if command -v timeout >/dev/null 2>&1; then WALLCLOCK=(timeout -k 15 "$LANE_TIMEOUT")
elif command -v gtimeout >/dev/null 2>&1; then WALLCLOCK=(gtimeout -k 15 "$LANE_TIMEOUT")   # macOS coreutils
else WALLCLOCK=(); echo "  (no timeout(1) on this machine — lanes run without a wall clock)"; fi
STATUS=0; SUMMARY=()
for lane in "${LANES[@]}"; do
  IFS='|' read -r name var db modules <<<"$lane"
  env WILLAB_REHEARSAL=1 JWT_SECRET=ci-placeholder-secret \
      SUPABASE_URL=https://ci-placeholder.invalid SUPABASE_KEY=ci-placeholder-key \
      "$var=$(dsn "$db")" \
      ${WALLCLOCK[@]+"${WALLCLOCK[@]}"} \
      "$PY" -m pytest $modules -p no:cacheprovider -q --tb=short >"$SOCK/lane.log" 2>&1
  rc=$?
  line="$(grep -E "passed|failed|error" "$SOCK/lane.log" | tail -1)"
  if [ "$rc" = 0 ]; then
    SUMMARY+=("  pass  $name: $line")
  elif [ "$rc" = 124 ] || [ "$rc" = 137 ]; then
    STATUS=1
    SUMMARY+=("  FAIL  $name: timed out after ${LANE_TIMEOUT}s — a hung test, not a slow one ($(tr -cd '.' <"$SOCK/lane.log" | wc -c) passed before the stall)")
  else
    STATUS=1
    SUMMARY+=("  FAIL  $name: $line")
    grep -E "^(FAILED|ERROR) " "$SOCK/lane.log" | head -20
    grep -E "^E  " "$SOCK/lane.log" | sort | uniq -c | sort -rn | head -5
  fi
done
echo "── rehearsal tier ─────────────────────────────────────────"
printf '%s\n' "${SUMMARY[@]}"
if [ "$STATUS" = 0 ]; then echo "rehearsal tier: GREEN (verified lanes)"
else echo "rehearsal tier: RED"; fi
exit "$STATUS"

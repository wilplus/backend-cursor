#!/usr/bin/env bash
#
# rehearsal_trigger.sh — does this change REQUIRE the PostgreSQL rehearsal tier?
#
# Exit 0 when the diff against the base branch touches a migration or an MLC-3
# storage path; exit 1 otherwise. Used by scripts/local_ci.sh and by the
# `checks` job in .github/workflows/tests.yml, so both agree on the trigger.
# The trigger is bound to the CHANGE, never to whether someone remembered
# (audit Q-T2, founder 2026-09-14).
#
#   scripts/rehearsal_trigger.sh          print the matching paths, exit 0/1
#   scripts/rehearsal_trigger.sh --quiet  exit code only
#   scripts/rehearsal_trigger.sh --why    one line naming what triggered it
#
# Base: origin/main, fetched only if absent: one commit deep in a shallow clone
# (a CI checkout), in full in a full one, where --depth=1 would make the clone
# and every worktree sharing it shallow. A diff that cannot be computed at all
# is treated as TRIGGERED: when in doubt, run the tier rather than silently
# skip it.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2

MODE="${1:-}"

# The paths whose change means "rehearse before you call this green".
TRIGGER_PATHS=(
  'migrations/'
  'tests/integration/'
  'scripts/rehearsal_tier.sh'
  'services/first_client_repository.py'
  'services/confident_moment_bundle_repository.py'
  'services/confident_moment_bundle.py'
  'services/confident_moment_delivery_worker.py'
  'services/confident_moment_user_media.py'
  'services/data_purge.py'
  'services/data_purge_registry.py'
  'services/rooting_phrase.py'
  'services/rooting_phrase_qualification_v1.py'
  'services/mlc3_first_client_feedback.py'
  'services/user_media_storage.py'
  'services/coach_video_storage.py'
  'services/lab_audio_storage.py'
  # The direct database path (N787) answers every table() and rpc() call.
  'services/db_postgres.py'
  # A rehearsal suite itself: changing one without running it proves nothing.
  'tests/test_*_postgres.py'
  # The edit-then-Take-2 path the take-rewrite lane walks on a real database
  # (founder lock 2026-09-30, B1-5: "An end-to-end test for edit-then-Take-2
  # exists and runs in the gate"): the Take 2 review, its rebuild plan, the
  # Slide's helper words and the Paragraph identity it mints and proves.
  'services/take_review.py'
  'services/take_rebuild.py'
  'services/slide_helper_words.py'
  'services/ideal_text_parts.py'
  # The dark frame's builder: its policy label and frame schema are what the
  # shadow writer and every V4 table check. #1207 changed both with no
  # migration, and every frame was refused from 2026-10-20 with CI green
  # (0489).
  'services/take_feedback_policy_v3.py'
)

if ! git rev-parse --verify -q origin/main >/dev/null; then
  if [ "$(git rev-parse --is-shallow-repository)" = true ]; then
    git fetch -q --depth=1 origin main >/dev/null 2>&1 || true
  else
    git fetch -q origin main >/dev/null 2>&1 || true
  fi
fi
if ! git rev-parse --verify -q origin/main >/dev/null; then
  [ "$MODE" = "--why" ] && echo "base branch unavailable; rehearsing to be safe"
  exit 0
fi
BASE="$(git merge-base origin/main HEAD 2>/dev/null || echo origin/main)"
CHANGED="$(git diff --name-only "$BASE" HEAD -- "${TRIGGER_PATHS[@]}" 2>/dev/null; git diff --name-only HEAD -- "${TRIGGER_PATHS[@]}" 2>/dev/null)"
CHANGED="$(printf '%s\n' "$CHANGED" | sed '/^$/d' | sort -u)"

if [ -z "$CHANGED" ]; then
  [ "$MODE" = "--why" ] && echo "no path on the trigger list changed (migrations, rehearsal suites, MLC-3 storage, edit-then-Take-2)"
  exit 1
fi
case "$MODE" in
  --quiet) ;;
  --why)   echo "changed: $(printf '%s' "$CHANGED" | tr '\n' ' ')" ;;
  *)       printf '%s\n' "$CHANGED" ;;
esac
exit 0

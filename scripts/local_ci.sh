#!/usr/bin/env bash
#
# local_ci.sh — run the `checks` job from .github/workflows/tests.yml on this
# machine, with the SAME interpreter and the SAME pinned tools.
#
# WHY THIS EXISTS (founder 2026-08-11) — AND WHY IT NO LONGER CLAIMS AN
# OVERRIDE (2026-09-24).
#
# This repo is private, so its Actions minutes come out of the account
# allowance, and the allowance ran out at ~15:30 UTC on 2026-08-11. Runs then
# failed at runner allocation: two red X's, zero billable ms, and no logs to
# download at all (HTTP 404 — the job never started). With no gate on GitHub,
# the founder ruled DO NOT UPGRADE — "I trust your local testing discipline...
# as long as your local gates (pytest, ruff, mypy) are green. Document the
# overrides in the squash commits."
#
# THAT OUTAGE IS OVER, AND THIS SCRIPT KEPT SAYING OTHERWISE. It printed the
# override paragraph unconditionally, with no check of any kind, so it went on
# asserting "minutes exhausted" all through 2026-09-24 while Actions was
# running `checks` and `evals` on every PR and going green. Eleven squash
# commits on main carry that false claim because it was copied from here.
# A script cannot know the billing state, so it no longer guesses: it reports
# what it actually ran and says nothing about GitHub.
#
# CI IS THE GATE AGAIN. This script is the fast local mirror of it — run it
# before pushing, then let Actions go green before merging. That is what it
# should always have been. An ad-hoc `pytest && ruff && mypy` typed from
# memory is NOT the CI job:
#
#   · the system python here is 3.11, CI pins 3.12.1;
#   · a system mypy is whatever was installed last (1.19.1 on this box),
#     CI pins mypy==2.3.0 — different majors disagree about real code;
#   · the quarantine list is six --ignore flags long, and forgetting one
#     turns a green run into a red one for environmental reasons, which is
#     exactly the noise that teaches people to ignore the gate;
#   · `mypy .` against the system site-packages sees different stubs than
#     `mypy .` against requirements.txt.
#
# So this script does not approximate the job. It builds the job's
# environment (.venv-ci, python 3.12, pinned ruff/mypy, requirements.txt)
# and runs the job's steps in the job's order with the job's env vars.
# test_local_ci_mirror.py fails if this file and the workflow drift apart.
#
#   ./scripts/local_ci.sh                  # the `checks` job
#   ./scripts/local_ci.sh --with-evals     # + the live-model probes (needs a key)
#   ./scripts/local_ci.sh --with-rehearsal # + the PostgreSQL rehearsal tier
#   ./scripts/local_ci.sh --no-setup       # skip dependency install, reuse .venv-ci
#
# The rehearsal tier (tests/*_postgres.py, scripts/rehearsal_tier.sh) is
# NOT opt-in when the change needs it: if the diff against origin/main touches
# migrations/ or an MLC-3 storage path, the tier runs whether or not
# --with-rehearsal was passed, and a tier that cannot run is RED. The trigger
# is the change, not discipline (audit Q-T2, founder 2026-09-14).
#
# Exit 0 means every gate CI would have run passed here. Anything else and
# the branch is not mergeable — the quota outage is not a licence to merge
# red, it is a licence to merge on THIS evidence instead of GitHub's.

set -uo pipefail

# ── The CI pins. Keep these identical to .github/workflows/tests.yml ──────
# (test_local_ci_mirror.py is the thing that makes "keep identical" real.)
CI_PYTHON="3.12.1"
CI_RUFF="ruff==0.15.8"
CI_MYPY="mypy==2.3.0"
CI_COV="pytest-cov==7.1.0"
CI_RADON="radon==6.0.1"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$REPO/.venv-ci"
PY="$VENV/bin/python"

WITH_EVALS=0
WITH_REHEARSAL=0
DO_SETUP=1
for arg in "$@"; do
  case "$arg" in
    --with-evals)     WITH_EVALS=1 ;;
    --with-rehearsal) WITH_REHEARSAL=1 ;;
    --no-setup)       DO_SETUP=0 ;;
    -h|--help)        sed -n '2,40p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

cd "$REPO" || exit 1

# No .env, because the job has none. python-dotenv's find_dotenv() walks up
# from the CALLING FILE, so a worktree under .claude/worktrees/<name>/ picked
# up the main checkout's .env — real R2 credentials — and failed three
# LabAudioStorageTests that pass in CI (2026-10-05). The root conftest.py
# honours this for the pinned python-dotenv 1.0.0, so it covers every pytest
# step (unit tier, rehearsal tier). The --with-evals scripts are not pytest:
# they still read a .env until python-dotenv is >= 1.2.0, which honours it
# natively.
export PYTHON_DOTENV_DISABLED=1

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
dim()  { printf '\033[2m%s\033[0m\n' "$*"; }

# ── The environment ───────────────────────────────────────────────────────
if [ "$DO_SETUP" = 1 ]; then
  MINOR="${CI_PYTHON%.*}"                       # 3.12.1 → 3.12
  BASE="$(command -v "python$MINOR" || true)"
  if [ -z "$BASE" ]; then
    echo "python$MINOR not found — CI runs $CI_PYTHON and this gate is only"
    echo "meaningful on the same minor. Install it, then re-run." >&2
    exit 2
  fi
  if [ ! -x "$PY" ]; then
    bold "→ building .venv-ci on $("$BASE" --version)"
    if command -v uv >/dev/null 2>&1; then
      uv venv --python "$BASE" "$VENV" >/dev/null || exit 2
    else
      "$BASE" -m venv "$VENV" || exit 2
    fi
  fi
  bold "→ installing the CI pins"
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$PY" -q \
      -r requirements.txt pytest "$CI_COV" "$CI_RUFF" "$CI_MYPY" "$CI_RADON" || exit 2
  else
    "$PY" -m pip install -q --upgrade pip || exit 2
    "$PY" -m pip install -q -r requirements.txt pytest "$CI_COV" "$CI_RUFF" "$CI_MYPY" "$CI_RADON" || exit 2
  fi
fi

if [ ! -x "$PY" ]; then
  echo ".venv-ci missing — run without --no-setup once." >&2
  exit 2
fi

# The patch level is allowed to differ (a local 3.12.9 is a fair stand-in for
# CI's 3.12.1); the MINOR is not, because that is where syntax and stdlib
# behaviour actually move.
HAVE="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
if [ "$HAVE" != "${CI_PYTHON%.*}" ]; then
  echo "venv is python $HAVE, CI is ${CI_PYTHON%.*} — refusing to call this a mirror." >&2
  exit 2
fi

# ── The steps, in the job's order ─────────────────────────────────────────
# Migrations first, deliberately, and for the same reason CI does it: it is
# the cheapest gate and the only one whose failure means "this would have
# broken prod on the next container start" (MIGRATE_ON_BOOT=1 — merging a
# migration IS running it).
NAMES=(); RESULTS=(); FAILED=0

step() {                                        # step <name> <cmd...>
  local name="$1"; shift
  bold "→ $name"
  if "$@"; then
    NAMES+=("$name"); RESULTS+=("pass")
  else
    NAMES+=("$name"); RESULTS+=("FAIL"); FAILED=1
  fi
}

step "Verify migration manifest" "$PY" scripts/migrate.py verify --verbose
step "Migration runner unit tests" "$PY" -m unittest tests.test_migrations -v
step "Ruff (lint)" "$VENV/bin/ruff" check .
step "Voice provider check" "$PY" scripts/no_elevenlabs.py
step "Mypy (type-check)" "$VENV/bin/mypy" .
step "Complexity ratchet" "$PY" scripts/complexity_ratchet.py
step "Complexity at 10" "$PY" scripts/complexity_c901.py
step "Silent-except ratchet" "$PY" scripts/except_ratchet.py

# Audit ledger (row X1). Same condition and same base as the workflow step.
# The fetch is the one line that does NOT copy it. CI's checkout is already
# shallow, so --depth=1 costs it nothing; on a full clone it writes `shallow`
# into the git dir the main checkout and every worktree share, and all of
# them lose their history behind origin/main's tip (#911, 2026-10-06). So the
# fetch keeps the clone's depth (test_local_ci_mirror.CloneDepthTests).
ledger_check() {
  [ -f docs/audit/LEDGER.md ] || { echo "no docs/audit/LEDGER.md — skipped"; return 0; }
  if [ "$(git rev-parse --is-shallow-repository)" = true ]; then
    git fetch -q --depth=1 origin main 2>/dev/null || true
  else
    git fetch -q origin main 2>/dev/null || true
  fi
  "$PY" scripts/ledger_check.py --base origin/main
}
step "Audit ledger check" ledger_check

# The docs guard (N107, N111). Same base as the workflow step, fetched the way
# the ledger check fetches it, so a full clone keeps its depth.
doc_guard() {
  if [ "$(git rev-parse --is-shallow-repository)" = true ]; then
    git fetch -q --depth=1 origin main 2>/dev/null || true
  else
    git fetch -q origin main 2>/dev/null || true
  fi
  "$PY" scripts/doc_guard.py --base origin/main
}
step "Docs guard" doc_guard

# The App Model's stories (N574). Right after the docs guard, as in the
# workflow: its fetch gives the baseline origin/main to be compared with.
step "App Model stories" "$PY" scripts/app_model_stories.py --check

# Minimal placeholder env, same as the workflow: enough that import-time
# guards don't hard-crash, and useless for reaching anything real.
# CI=1 is what GitHub Actions exports on its own; tests marked CI-only (the
# librosa cold-start suite, audit Q-T11) key on it, so the gate must set it
# too or it would silently cover less than the workflow does.
step "Run unit-tier tests" env \
  CI=1 \
  JWT_SECRET=ci-placeholder-secret \
  SUPABASE_URL=https://ci-placeholder.invalid \
  SUPABASE_KEY=ci-placeholder-key \
  "$PY" -m pytest \
    --cov=services --cov=routes --cov-report=json:coverage.json \
    -p no:cacheprovider -q

# Per-file floor on the NAMED F1 modules only (audit Q-T12). Same script,
# same floors file as the workflow.
step "F1 coverage floor" "$PY" scripts/coverage_floor.py coverage.json

# ── The rehearsal tier (PostgreSQL) ───────────────────────────────────────
# Required by the change, or opted in. scripts/rehearsal_trigger.sh decides
# (same script the workflow runs), so the local gate and CI agree on WHEN;
# scripts/rehearsal_tier.sh is the HOW.
REHEARSAL="not run (--with-rehearsal not passed; no migration or MLC-3 storage change)"
if [ "$WITH_REHEARSAL" = 1 ] || scripts/rehearsal_trigger.sh --quiet; then
  if [ "$WITH_REHEARSAL" = 1 ]; then
    REHEARSAL="ran (--with-rehearsal)"
  else
    REHEARSAL="ran (REQUIRED: $(scripts/rehearsal_trigger.sh --why))"
  fi
  step "Rehearsal tier (PostgreSQL)" env REHEARSAL_PYTHON="$PY" scripts/rehearsal_tier.sh
fi

# ── The evals job (opt-in: live model calls, pennies per run) ─────────────
# CI skips these GREEN when the key is absent, so an unkeyed local run is
# not a failure — but it IS a gap, and the summary says so rather than
# letting a partial run read as a full one.
EVALS="skipped (--with-evals not passed)"
if [ "$WITH_EVALS" = 1 ]; then
  if [ -z "${OPENAI_API_KEY:-}" ]; then
    EVALS="SKIPPED — OPENAI_API_KEY not set"
  else
    EVALS="ran"
    export JWT_SECRET=ci-placeholder-secret
    export SUPABASE_URL=https://ci-placeholder.invalid
    export SUPABASE_KEY=ci-placeholder-key
    # A well-formed FAKE service-role JWT: supabase-py validates the shape at
    # client construction and raises on an arbitrary string. Same token the
    # workflow uses; it connects to nothing (the URL is invalid).
    export SUPABASE_SERVICE_ROLE_KEY="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZS1kZW1vIiwicm9sZSI6InNlcnZpY2Vfcm9sZSIsImV4cCI6MTk4MzgxMjk5Nn0.EGIM96RAZx35lJzdJsyH-qQwv8Hdp7fsn3W0YpN81IU"
    if [ -f tests/evals/master_doc_probe.py ]; then
      step "Master-doc probe" "$PY" tests/evals/master_doc_probe.py
      step "Golden evals for changed prompts" "$PY" tests/evals/run_prompt_evals.py --all
    else
      EVALS="skipped (the MVP chat calls no model)"
    fi
  fi
fi

# ── The summary, written to be pasted ────────────────────────────────────
echo
bold "── local CI ──────────────────────────────────────────────"
for i in "${!NAMES[@]}"; do
  printf '  %-4s %s\n' "${RESULTS[$i]}" "${NAMES[$i]}"
done
dim "  evals: $EVALS"
dim "  rehearsal tier: $REHEARSAL"
echo

if [ "$FAILED" != 0 ]; then
  bold "RED — do not merge."
  exit 1
fi

SHA="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
bold "GREEN — every gate the \`checks\` job runs passed here."
echo
dim "For the squash commit:"
cat <<EOF

  Gate: scripts/local_ci.sh at $SHA — GREEN, 0 failed steps. Python
  ${CI_PYTHON%.*} with the pinned $CI_RUFF / $CI_MYPY: migration manifest,
  migration runner, ruff, mypy, complexity ratchet, the unit tier and the F1
  coverage floor. Evals: $EVALS. Rehearsal tier: $REHEARSAL.

  This is the local mirror, not a substitute for CI. Let GitHub Actions go
  green before merging, and say what IT did — do not claim an outage this
  script cannot observe.
EOF

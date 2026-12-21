#!/bin/sh
# Voice worker. Start Command: sh bin/railway-worker.sh
set -eu
cd "$(dirname "$0")/.."
export PATH="${PATH}:/opt/mfa/bin"
export MFA_ROOT_DIR="${MFA_ROOT_DIR:-/opt/mfa/models}"
if ! command -v mfa >/dev/null 2>&1; then
  sh "$(dirname "$0")/install-mfa.sh" || echo "[startup] WARNING: Montreal Forced Aligner install failed"
  export PATH="${PATH}:/opt/mfa/bin"
fi
if command -v mfa >/dev/null 2>&1; then
  echo "[startup] mfa $(mfa version)"
else
  echo "[startup] WARNING: Montreal Forced Aligner is not on PATH"
fi
exec python voice_worker.py

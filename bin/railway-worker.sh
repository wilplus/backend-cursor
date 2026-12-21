#!/bin/sh
# Voice worker. Start Command: sh bin/railway-worker.sh
set -eu
cd "$(dirname "$0")/.."
exec python voice_worker.py

#!/bin/sh
# Install only on the processing worker. Don't change the app interpreter's dependencies.
set -eu
[ "${RAILWAY_SERVICE_NAME:-}" = worker ] || exit 0
python -m pip install --no-cache-dir --no-compile --target .pitch-packages -r requirements-tremble.txt
FCNF0_CHECKPOINT="$PWD/.pitch.pt" python - <<'PY'
import os
import shutil
import urllib.request
from services.tremble_detector import checkpoint

url = "https://huggingface.co/maxrmorrison/fcnf0-plus-plus/resolve/main/fcnf0%2B%2B.pt"
with urllib.request.urlopen(url, timeout=90) as src, open(os.environ["FCNF0_CHECKPOINT"], "wb") as dst:
    shutil.copyfileobj(src, dst)
checkpoint()
PY

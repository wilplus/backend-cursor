#!/usr/bin/env bash
# The drill on your own computer. The first start installs and downloads; later starts take seconds.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"  # where uv installs itself; an open window does not know it yet
command -v uv >/dev/null || { echo "First install uv: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; }
env="${DRILL_ENV:-$HOME/.cache/willpowerlab-drill}"
[ -x "$env/bin/python" ] || uv venv -q --python 3.12 "$env"
uv pip install -q --python "$env/bin/python" -r drill/requirements.txt
# On its own: it asks for a whole web demo that the drill does not use.
uv pip install -q --python "$env/bin/python" --no-deps qwen-tts==0.1.1
# Once these models have worked, later starts need no internet.
export DRILL_READY="$env/ready-$(cat drill/ear.py drill/reader.py drill/voice.py | cksum | cut -d' ' -f1)"
[ -f "$DRILL_READY" ] && export HF_HUB_OFFLINE=1
# An older drill may still be running in another window. Only one can use the address, so the new one takes over.
if pkill -f -- "-m drill[.]server"; then sleep 2; fi
export PYTORCH_ENABLE_MPS_FALLBACK=1 TOKENIZERS_PARALLELISM=false HF_HUB_DISABLE_TELEMETRY=1
exec "$env/bin/python" -m drill.server

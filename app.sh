#!/bin/bash
# FormFill — local app: drop any PDF form, paste your data, download the filled document.
# Usage: ./app.sh [--port 8765] [--no-browser]
# Claude-powered mapping: export ANTHROPIC_API_KEY=... before starting (otherwise the offline mapper is used).
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/formfill ] || ! .venv/bin/python -c "import anthropic, formfill.ui, formfill.lexicon" 2>/dev/null; then
  echo "=== Preparing .venv (one-time, ~1 min) ==="
  [ -d .venv ] || python3 -m venv .venv
  .venv/bin/pip install -q -e '.[dev]'
fi

exec .venv/bin/formfill ui "$@"

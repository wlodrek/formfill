#!/bin/bash
# Fill the wojewoda invitation form with the example (synthetic) data and render PNG previews.
# Usage: ./run.sh [data.json]      — real personal data belongs in private/ (git-ignored).
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/formfill ]; then
  echo "=== Setting up .venv (one-time) ==="
  python3 -m venv .venv
  .venv/bin/pip install -q -e '.[dev]'
fi

DATA="${1:-data/input_data.json}"
MANIFEST="templates/pl.wojewoda.zaproszenie/manifest.json"

echo "=== 1. Tests ==="
.venv/bin/python -m pytest -q -p no:warnings

echo "=== 2. Fill ==="
.venv/bin/formfill fill --manifest "$MANIFEST" --data "$DATA" \
  --output output/wniosek_zaproszenie_wypelniony.pdf \
  --plan output/render_plan.json \
  --preview verification/

echo "=== Done: output/wniosek_zaproszenie_wypelniony.pdf (previews in verification/) ==="

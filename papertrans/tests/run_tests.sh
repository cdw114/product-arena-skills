#!/usr/bin/env bash
# Self-check for papertrans. Usage: bash tests/run_tests.sh path/to/paper.pdf
set -euo pipefail
export PYTHONUTF8=1
export PYTHONPATH="$(cd "$(dirname "$0")/.." && pwd)${PYTHONPATH:+:$PYTHONPATH}"
if [[ $# -lt 1 ]]; then
  echo "Usage: bash tests/run_tests.sh path/to/paper.pdf [output-dir]" >&2
  exit 2
fi
PDF="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
OUT="${2:-work/_selftest}"
cd "$(dirname "$0")/.."
PYTHON_BIN="python3"
command -v python3 >/dev/null 2>&1 || PYTHON_BIN="python"
"$PYTHON_BIN" -m unittest discover -s tests
"$PYTHON_BIN" -m papertrans.cli prepare "$PDF" --out "$OUT" --lang zh > /dev/null
"$PYTHON_BIN" tests/sim_translate.py "$OUT" none
"$PYTHON_BIN" -m papertrans.cli assemble "$OUT"
test -s "$OUT/bilingual.md"
test -s "$OUT/verify.json"
test -s "$OUT/result.json"

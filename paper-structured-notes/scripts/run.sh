#!/usr/bin/env bash
# Bash entry point. See run.py for the shared command usage.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONDONTWRITEBYTECODE=1
exec "${PYTHON:-python3}" -B -X utf8 "$HERE/run.py" "$@"

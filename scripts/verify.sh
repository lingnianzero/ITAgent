#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if command -v uv >/dev/null 2>&1; then
  uv_cmd=uv
elif [[ -x .bootstrap/bin/uv ]]; then
  uv_cmd=.bootstrap/bin/uv
else
  echo "Install uv first: https://docs.astral.sh/uv/" >&2
  exit 1
fi
"$uv_cmd" sync --locked --group dev
"$uv_cmd" run --no-sync ruff check .
"$uv_cmd" run --no-sync ruff format --check .
"$uv_cmd" run --no-sync pytest -q
"$uv_cmd" run --no-sync python -m unittest discover -s vendor/adapt/tests -t vendor/adapt -q

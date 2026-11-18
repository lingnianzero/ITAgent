#!/usr/bin/env bash
# Run in a network-enabled WSL terminal, from any working directory.
set -euo pipefail
cd "$(dirname "$0")/.."
# The project extra locks CPU wheels and all transitive inference dependencies.
uv sync --locked --extra embedding --group dev
.venv/bin/helpdesk embedding-prepare

#!/usr/bin/env bash
set -euo pipefail

# Quick-start Geospatial Dashboard di Laptop/Linux (SQLite mode, tanpa Docker/PostgreSQL)
if [ ! -f ".env" ]; then
  echo "[INFO] File .env belum ditemukan. Salin .env.example -> .env dan isi variabel [WAJIB] terlebih dahulu."
  cp .env.example .env
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

export DB_ENGINE=sqlite
export SQLITE_PATH="${SQLITE_PATH:-$(pwd)/data-local/geospatial_local.db}"
export SEED_SAMPLE_DATA="${SEED_SAMPLE_DATA:-true}"
export PORT="${PORT:-8105}"

echo "Starting Geospatial Dashboard (SQLite mode) on http://localhost:${PORT}"
if [ -x ".venv/bin/python" ]; then
  exec .venv/bin/python app.py
else
  exec python3 app.py
fi

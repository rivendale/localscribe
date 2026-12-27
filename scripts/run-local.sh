#!/usr/bin/env bash
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

HOST="${LOCALSCRIBE_HOST:-127.0.0.1}"
PORT="${LOCALSCRIBE_PORT:-8768}"

export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"
echo "Starting LocalScribe on http://${HOST}:${PORT} (vault: ${LOCALSCRIBE_VAULT_DIR:-$HOME/localscribe-vault})"
exec python3 -m uvicorn --factory localscribe.app:create_app --host "${HOST}" --port "${PORT}" --no-access-log

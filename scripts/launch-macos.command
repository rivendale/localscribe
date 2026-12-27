#!/usr/bin/env bash
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

HOST="127.0.0.1"
PORT="8768"
export LOCALSCRIBE_VAULT_DIR="${LOCALSCRIBE_VAULT_DIR:-${HOME}/localscribe-vault}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 not found. Install Python 3.11+ (e.g., from python.org or Homebrew) and retry."
  read -r -p "Press Enter to close..." _
  exit 1
fi

if [ -x ".venv/bin/python" ]; then
  if ! .venv/bin/python -I -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
    echo "Error: existing .venv uses Python older than 3.11. Remove .venv and re-run after installing Python 3.11+."
    read -r -p "Press Enter to close..." _
    exit 1
  fi
else
  if ! python3 -I -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
    echo "Error: Python 3.11+ is required (macOS ships Python 3.9). Install Python 3.11+ from python.org or Homebrew."
    read -r -p "Press Enter to close..." _
    exit 1
  fi
  echo "Creating local virtual environment in .venv ..."
  python3 -m venv .venv
fi

if ! .venv/bin/python -I -c "import localscribe" >/dev/null 2>&1; then
  echo "Installing LocalScribe into .venv ..."
  .venv/bin/python -m pip install -e .
fi

URL="http://${HOST}:${PORT}"
echo "Starting LocalScribe on ${URL} (vault: ${LOCALSCRIBE_VAULT_DIR})"
echo "Press Ctrl+C to stop."
if command -v open >/dev/null 2>&1; then
  (sleep 2; open "${URL}") >/dev/null 2>&1 &
fi
exec .venv/bin/python -m localscribe.cli serve --host "${HOST}" --port "${PORT}"

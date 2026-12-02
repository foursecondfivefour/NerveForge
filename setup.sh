#!/usr/bin/env bash
# Kept so that older instructions keep working. The installer is Python now:
# one program for Linux, macOS, Windows and Termux, with the same steps and the
# same explanations. This script only finds a Python 3.10+ and hands over.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if [[ "${EUID}" -eq 0 ]]; then
  echo "Run this as your normal user, not with sudo: bash setup.sh" >&2
  echo "(The installer asks for elevated rights itself when a step needs them.)" >&2
  exit 2
fi

PYTHON=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PYTHON="$candidate"
    break
  fi
done

if [[ -z "$PYTHON" ]]; then
  echo "Python 3.10 or newer is required and was not found." >&2
  echo "Install it (apt install python3, brew install python, pkg install python)" >&2
  echo "and run this script again." >&2
  exit 2
fi

echo "Using $("$PYTHON" -c 'import sys; print(sys.executable)')"
exec "$PYTHON" "$ROOT/nerveforge" install "$@"

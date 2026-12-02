#!/usr/bin/env bash
# Kept so that older instructions keep working. The real installer is Python:
# `./nerveforge install`. This script only makes sure the two things Termux does
# not ship are present, then hands over.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v pkg >/dev/null 2>&1; then
  echo "This script is for Termux on Android. Elsewhere use: ./nerveforge install" >&2
  exit 2
fi

pkg install -y python >/dev/null || true

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python could not be installed. Run: pkg update && pkg install python" >&2
  exit 2
fi

termux-setup-storage 2>/dev/null || true

exec python3 "$ROOT/nerveforge" install "$@"

#!/usr/bin/env bash
# Run in the foreground so dev flags, logs and the recorder follow the game.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
game="$root/build/Kart64x.app/Contents/MacOS/Kart64x"
if [[ ! -x "$game" ]]; then
    echo "Missing Kart64x.app. Run scripts/build.sh first." >&2
    exit 1
fi
exec "$game"

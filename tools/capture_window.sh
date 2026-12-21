#!/usr/bin/env bash
# Screenshot one process's window (even if other windows overlap it).
# Usage: tools/capture_window.sh <pid> <out.png>
set -euo pipefail
readonly ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly HELPER="$ROOT/tools/bin/window_id"
if [[ ! -x "$HELPER" || "$ROOT/tools/window_id.swift" -nt "$HELPER" ]]; then
    swiftc -O "$ROOT/tools/window_id.swift" -o "$HELPER"
fi
readonly WINDOW_ID="$("$HELPER" "$1")"
screencapture -x -o -l "$WINDOW_ID" "$2"
echo "captured window $WINDOW_ID of pid $1 -> $2"

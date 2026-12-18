#!/usr/bin/env bash
# Run the kart64x crossover demo (see docs/handoff-protocol.md):
#   1. start sm64coopdx in standby (hidden, castle pre-loaded) with the kart64x mod,
#   2. wait for "[kart64x] READY" on its stdout,
#   3. start SpaghettiKart with KART64X_SOCK so it hands off at the castle door.
#
# Environment overrides:
#   KART64X_SOCK        socket path (default /tmp/kart64x.sock)
#   KART64X_SM64_APP    sm64coopdx .app (default external/sm64coopdx/build/us_pc/sm64coopdx.app)
#   KART64X_MK64_APP    SpaghettiKart .app (default external/SpaghettiKart/build-cmake/SpaghettiKart.app)
#   KART64X_SM64_ARGS   extra sm64coopdx arguments, e.g. "--savepath <dir> --configfile <dir>/sm64config.txt"
#   KART64X_DEV_BOOT, KART64X_DEV_DOOR   passed through to SpaghettiKart (dev shortcuts)
set -euo pipefail

readonly ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly SOCK="${KART64X_SOCK:-/tmp/kart64x.sock}"
readonly SM64_APP="${KART64X_SM64_APP:-$ROOT/external/sm64coopdx/build/us_pc/sm64coopdx.app}"
readonly MK64_APP="${KART64X_MK64_APP:-$ROOT/external/SpaghettiKart/build-cmake/SpaghettiKart.app}"
readonly LOG_DIR="$ROOT/logs"
readonly SM64_LOG="$LOG_DIR/sm64.log"
readonly MK64_LOG="$LOG_DIR/mk64.log"
readonly READY_TIMEOUT_S=60

bundle_executable() {
    local app="$1"
    local name
    name="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$app/Contents/Info.plist" 2>/dev/null || true)"
    if [[ -z "$name" ]]; then
        name="$(basename "$app" .app)"
    fi
    echo "$app/Contents/MacOS/$name"
}

readonly SM64_BIN="$(bundle_executable "$SM64_APP")"
readonly MK64_BIN="$(bundle_executable "$MK64_APP")"

for bin in "$SM64_BIN" "$MK64_BIN"; do
    if [[ ! -x "$bin" ]]; then
        echo "[kart64x] missing executable: $bin" >&2
        exit 1
    fi
done

mkdir -p "$LOG_DIR"

SM64_PID=""
MK64_PID=""
cleanup() {
    [[ -n "$MK64_PID" ]] && kill "$MK64_PID" 2>/dev/null || true
    [[ -n "$SM64_PID" ]] && kill "$SM64_PID" 2>/dev/null || true
}
trap cleanup INT TERM

# shellcheck disable=SC2206  # word-splitting of the extra args is intended
readonly SM64_EXTRA_ARGS=(${KART64X_SM64_ARGS:-})

echo "[kart64x] starting sm64coopdx in standby (log: $SM64_LOG)"
"$SM64_BIN" --standby "$SOCK" --disable-mods --enable-mod kart64x ${SM64_EXTRA_ARGS[@]+"${SM64_EXTRA_ARGS[@]}"} >"$SM64_LOG" 2>&1 &
SM64_PID=$!

readonly START_S=$SECONDS
until grep -q '^\[kart64x\] READY' "$SM64_LOG" 2>/dev/null; do
    if ! kill -0 "$SM64_PID" 2>/dev/null; then
        echo "[kart64x] sm64coopdx exited before READY; see $SM64_LOG" >&2
        exit 1
    fi
    if (( SECONDS - START_S >= READY_TIMEOUT_S )); then
        echo "[kart64x] sm64coopdx not READY after ${READY_TIMEOUT_S}s; aborting" >&2
        cleanup
        exit 1
    fi
    sleep 0.2
done
echo "[kart64x] sm64coopdx READY after $(( SECONDS - START_S ))s"

echo "[kart64x] starting SpaghettiKart (log: $MK64_LOG)"
KART64X_SOCK="$SOCK" "$MK64_BIN" >"$MK64_LOG" 2>&1 &
MK64_PID=$!

# MK64 exits after the handoff; SM64 keeps running until the player quits it.
wait "$MK64_PID" || true
MK64_PID=""
wait "$SM64_PID" || true

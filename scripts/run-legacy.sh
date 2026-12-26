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
#   KART64X_SM64_SAVE   sm64coopdx save/config folder (default build/sm64-demo-save; never your normal one)
#   KART64X_SM64_ARGS   extra sm64coopdx arguments
#   KART64X_MK64_HOME   SpaghettiKart data folder (SHIP_HOME; default build/mk64-demo-home; never your normal one)
#   KART64X_DOOR_SOUND  SM64 door sound WAV for SpaghettiKart (default build/kart64x/sm64-door-open.wav)
#   KART64X_DEV_BOOT, KART64X_DEV_DOOR   passed through to SpaghettiKart (dev shortcuts)
set -euo pipefail

readonly ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly SOCK="${KART64X_SOCK:-/tmp/kart64x.sock}"
readonly SM64_APP="${KART64X_SM64_APP:-$ROOT/external/sm64coopdx/build/us_pc/sm64coopdx.app}"
readonly MK64_APP="${KART64X_MK64_APP:-$ROOT/external/SpaghettiKart/build-cmake/SpaghettiKart.app}"
readonly LOG_DIR="$ROOT/logs"
readonly SM64_LOG="$LOG_DIR/sm64.log"
readonly MK64_LOG="$LOG_DIR/mk64.log"
readonly SM64_SAVE="${KART64X_SM64_SAVE:-$ROOT/build/sm64-demo-save}"
readonly SM64_ROM="$ROOT/roms/sm64.us.z64"
readonly MK64_HOME="${KART64X_MK64_HOME:-$ROOT/build/mk64-demo-home}"
readonly MK64_O2R="$ROOT/external/SpaghettiKart/build-cmake/mk64.o2r"
readonly DOOR_SOUND="${KART64X_DOOR_SOUND:-$ROOT/build/kart64x/sm64-door-open.wav}"
readonly MK64_USER_CONFIG="$HOME/Library/Application Support/SpaghettiKart/spaghettify.cfg.json"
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

mkdir -p "$LOG_DIR" "$SM64_SAVE"

# Dedicated SM64 save folder, so the demo never touches the normal sm64coopdx config.
if [[ ! -f "$SM64_SAVE/baserom.us.z64" ]]; then
    if [[ ! -f "$SM64_ROM" ]]; then
        echo "[kart64x] missing $SM64_ROM (run tools/verify_roms.py)" >&2
        exit 1
    fi
    cp "$SM64_ROM" "$SM64_SAVE/sm64.us.z64"
fi

SM64_PID=""
MK64_PID=""
cleanup() {
    [[ -n "$MK64_PID" ]] && kill "$MK64_PID" 2>/dev/null || true
    [[ -n "$SM64_PID" ]] && kill "$SM64_PID" 2>/dev/null || true
    MK64_PID=""
    SM64_PID=""
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT TERM
trap 'cleanup; exit 129' HUP

# shellcheck disable=SC2206  # word-splitting of the extra args is intended
readonly SM64_EXTRA_ARGS=(${KART64X_SM64_ARGS:-})

echo "[kart64x] starting sm64coopdx in standby (log: $SM64_LOG)"
"$SM64_BIN" --standby "$SOCK" --savepath "$SM64_SAVE" --configfile sm64config.txt \
    --disable-mods --enable-mod kart64x ${SM64_EXTRA_ARGS[@]+"${SM64_EXTRA_ARGS[@]}"} >"$SM64_LOG" 2>&1 &
SM64_PID=$!

readonly START_S=$SECONDS
until grep -q '^\[kart64x\] READY' "$SM64_LOG" 2>/dev/null; do
    if ! kill -0 "$SM64_PID" 2>/dev/null; then
        echo "[kart64x] sm64coopdx exited before READY; see $SM64_LOG" >&2
        exit 1
    fi
    if (( SECONDS - START_S >= READY_TIMEOUT_S )); then
        echo "[kart64x] sm64coopdx not READY after ${READY_TIMEOUT_S}s; aborting" >&2
        exit 1
    fi
    sleep 0.2
done
echo "[kart64x] sm64coopdx READY after $(( SECONDS - START_S ))s"

# SpaghettiKart gets its own data folder so the crossover window settings never reach your
# normal config. Seed it with the extracted assets (so it doesn't re-extract) and, the first
# time only, a copy of your normal config (controller mappings, options).
mkdir -p "$MK64_HOME"
if [[ ! -e "$MK64_HOME/mk64.o2r" ]]; then
    if [[ ! -f "$MK64_O2R" ]]; then
        echo "[kart64x] missing $MK64_O2R (build SpaghettiKart and extract its assets first)" >&2
        exit 1
    fi
    ln -sfn "$MK64_O2R" "$MK64_HOME/mk64.o2r"
fi
if [[ ! -e "$MK64_HOME/spaghettify.cfg.json" && -f "$MK64_USER_CONFIG" ]]; then
    cp "$MK64_USER_CONFIG" "$MK64_HOME/spaghettify.cfg.json"
fi

echo "[kart64x] starting SpaghettiKart (data: $MK64_HOME, log: $MK64_LOG)"
SHIP_HOME="$MK64_HOME" KART64X_SOCK="$SOCK" KART64X_DOOR_SOUND="$DOOR_SOUND" "$MK64_BIN" >"$MK64_LOG" 2>&1 &
MK64_PID=$!

# MK64 exits after the handoff; SM64 keeps running until the player quits it.
wait "$MK64_PID" || true
MK64_PID=""

# Without a handoff SM64 is still hidden in standby: don't leave it running.
if ! grep -q '^\[kart64x\] SHOWN' "$SM64_LOG"; then
    echo "[kart64x] SpaghettiKart exited without a handoff; stopping sm64coopdx" >&2
    exit 1
fi
wait "$SM64_PID" || true
SM64_PID=""

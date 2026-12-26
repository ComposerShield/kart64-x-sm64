#!/usr/bin/env bash
# Record the crossover demo as one video: MK64, the handoff and SM64, with game audio.
#   1. build the ScreenCaptureKit recorder (tools/recorder/kart64x_record.swift) if needed,
#   2. start it on the main display, filtered to the two games' windows and audio,
#   3. once it is CAPTURING, run scripts/run-demo.sh with the same arguments and environment,
#   4. when the demo ends (or on Ctrl-C), stop the recorder and print the saved file.
# Output: recordings/kart64x-demo-<YYYYmmdd-HHMMSS>.mov. Recorder log: logs/record.log.
#
# Environment (plus everything run-demo.sh reads):
#   KART64X_RECORD_CODEC  hevc (default) or h264
set -euo pipefail

readonly ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly RECORDER_SRC="$ROOT/tools/recorder/kart64x_record.swift"
readonly RECORDER_BIN="$ROOT/build/kart64x/kart64x-record"
readonly SM64_APP="${KART64X_SM64_APP:-$ROOT/external/sm64coopdx/build/us_pc/sm64coopdx.app}"
readonly MK64_APP="${KART64X_MK64_APP:-$ROOT/external/SpaghettiKart/build-cmake/SpaghettiKart.app}"
readonly CODEC="${KART64X_RECORD_CODEC:-hevc}"
readonly RECORDINGS_DIR="$ROOT/recordings"
readonly OUTPUT="$RECORDINGS_DIR/kart64x-demo-$(date +%Y%m%d-%H%M%S).mov"
readonly RECORD_LOG="$ROOT/logs/record.log"
readonly CAPTURE_TIMEOUT_S=20
readonly SAVE_TIMEOUT_S=60

if [[ ! -x "$RECORDER_BIN" || "$RECORDER_SRC" -nt "$RECORDER_BIN" ]]; then
    echo "[kart64x] building recorder"
    mkdir -p "$(dirname "$RECORDER_BIN")"
    swiftc -O -o "$RECORDER_BIN" "$RECORDER_SRC"
fi

# Filter by bundle ID; an app whose Info.plist has none (sm64coopdx) is matched by its path.
app_filter_args=()
for app in "$MK64_APP" "$SM64_APP"; do
    bundle_id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Contents/Info.plist" 2>/dev/null || true)"
    if [[ -n "$bundle_id" ]]; then
        app_filter_args+=(--bundle-id "$bundle_id")
    else
        app_filter_args+=(--app "$app")
    fi
done
readonly app_filter_args

mkdir -p "$RECORDINGS_DIR" "$(dirname "$RECORD_LOG")"

RECORDER_PID=""
DEMO_PID=""

stop_recorder() {
    [[ -n "$RECORDER_PID" ]] || return 0
    kill -INT "$RECORDER_PID" 2>/dev/null || true
    local waited_s=0
    while kill -0 "$RECORDER_PID" 2>/dev/null && (( waited_s < SAVE_TIMEOUT_S )); do
        sleep 1
        waited_s=$(( waited_s + 1 ))
    done
    if kill -0 "$RECORDER_PID" 2>/dev/null; then
        echo "[kart64x] recorder did not finish in ${SAVE_TIMEOUT_S}s; stopping it" >&2
        kill -KILL "$RECORDER_PID" 2>/dev/null || true
    fi
    local status=0
    wait "$RECORDER_PID" 2>/dev/null || status=$?
    RECORDER_PID=""

    local saved_line
    saved_line="$(grep '^\[record\] SAVED ' "$RECORD_LOG" || true)"
    if [[ -n "$saved_line" ]]; then
        echo "[kart64x] recording saved: ${saved_line#\[record\] SAVED }"
    else
        echo "[kart64x] recording was not saved; see $RECORD_LOG" >&2
        tail -n 5 "$RECORD_LOG" >&2 || true
        return 1
    fi
    return "$status"
}

stop_demo() {
    [[ -n "$DEMO_PID" ]] || return 0
    # run-demo.sh's own trap stops the games it started.
    kill -TERM "$DEMO_PID" 2>/dev/null || true
    wait "$DEMO_PID" 2>/dev/null || true
    DEMO_PID=""
}

# The recorder stops first so the video ends on the game, not on windows closing.
cleanup() {
    stop_recorder || true
    stop_demo
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT TERM
trap 'cleanup; exit 129' HUP

echo "[kart64x] starting recorder (log: $RECORD_LOG)"
: >"$RECORD_LOG"
"$RECORDER_BIN" --output "$OUTPUT" --codec "$CODEC" "${app_filter_args[@]}" >"$RECORD_LOG" 2>&1 &
RECORDER_PID=$!

# Never start the games unless the take is being recorded.
readonly START_S=$SECONDS
until grep -q '^\[record\] CAPTURING' "$RECORD_LOG" 2>/dev/null; do
    if ! kill -0 "$RECORDER_PID" 2>/dev/null; then
        wait "$RECORDER_PID" 2>/dev/null || true
        RECORDER_PID=""
        echo "[kart64x] recorder failed to start; not launching the games:" >&2
        cat "$RECORD_LOG" >&2
        exit 1
    fi
    if (( SECONDS - START_S >= CAPTURE_TIMEOUT_S )); then
        echo "[kart64x] recorder not capturing after ${CAPTURE_TIMEOUT_S}s; not launching the games" >&2
        exit 1
    fi
    sleep 0.2
done
echo "[kart64x] recording to $OUTPUT"

"$ROOT/scripts/run-demo.sh" "$@" &
DEMO_PID=$!
demo_status=0
wait "$DEMO_PID" || demo_status=$?
DEMO_PID=""

stop_recorder || exit $?
exit "$demo_status"

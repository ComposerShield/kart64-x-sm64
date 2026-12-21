#!/usr/bin/env bash
# Unattended end-to-end check of the MK64 -> SM64 handoff using the dev autopilot.
# Boots MK64 straight into a Royal Raceway GP, places the kart at the castle door,
# holds the throttle, and screenshots both windows through the handoff.
# Leaves both games closed afterwards. Output: logs/e2e/.
set -uo pipefail

readonly ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly OUT="$ROOT/logs/e2e"
readonly SM64_LOG="$ROOT/logs/sm64.log"
readonly MK64_LOG="$ROOT/logs/mk64.log"
readonly TIMEOUT_TICKS=180   # 0.5 s each

mkdir -p "$OUT"
find "$OUT" -name '*.png' -delete
# Stale logs from an earlier run would satisfy the SHOWN check immediately.
rm -f "$SM64_LOG" "$MK64_LOG"

KART64X_DEV_BOOT=1 KART64X_DEV_DOOR=1 KART64X_DEV_DRIVE=1 \
    "$ROOT/scripts/run-demo.sh" >"$OUT/run-demo.out" 2>&1 &
readonly DEMO_PID=$!

# Match only this checkout's binaries, never another copy the user may be running.
sm64_pid() { pgrep -f "$ROOT/external/sm64coopdx/build/us_pc/sm64coopdx.app/Contents/MacOS/sm64coopdx --standby" | head -1; }
mk64_pid() { pgrep -f "$ROOT/external/SpaghettiKart/build-cmake/SpaghettiKart.app/Contents/MacOS" | head -1; }
capture() { [[ -n "$1" ]] && "$ROOT/tools/capture_window.sh" "$1" "$OUT/$2.png" >/dev/null 2>&1; }

start_s=$SECONDS
shown=0
for tick in $(seq -w 1 "$TIMEOUT_TICKS"); do
    capture "$(mk64_pid)" "mk-$tick"
    if grep -q '^\[kart64x\] SHOWN' "$SM64_LOG" 2>/dev/null; then
        shown=1
        break
    fi
    if ! kill -0 "$DEMO_PID" 2>/dev/null; then
        echo "run-demo.sh exited early"
        break
    fi
    sleep 0.5
done

if (( shown )); then
    readonly SM_PID="$(sm64_pid)"
    for label in 0.3s 1s 2s 4s 7s 10s; do
        case "$label" in
            0.3s) sleep 0.3 ;; 1s) sleep 0.7 ;; 2s) sleep 1 ;; 4s) sleep 2 ;; 7s) sleep 3 ;; 10s) sleep 3 ;;
        esac
        capture "$SM_PID" "sm-after-$label"
    done
fi

echo "elapsed $(( SECONDS - start_s ))s, shown=$shown"
echo "--- sm64 [kart64x] lines"; grep '\[kart64x\]' "$SM64_LOG" | head -30
echo "--- mk64 [kart64x] lines"; grep '\[kart64x\]' "$MK64_LOG" | head -40

kill "$DEMO_PID" 2>/dev/null
sleep 1
for pid in $(sm64_pid) $(mk64_pid); do kill "$pid" 2>/dev/null; done
wait "$DEMO_PID" 2>/dev/null
exit $(( shown ? 0 : 1 ))

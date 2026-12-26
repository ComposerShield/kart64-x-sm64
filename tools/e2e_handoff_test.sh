#!/usr/bin/env bash
# Unattended end-to-end check of the MK64 -> SM64 handoff using the dev autopilot.
# Boots MK64 straight into a Royal Raceway GP, places the kart at the castle door,
# holds the throttle, and screenshots both windows through the handoff.
# Leaves both games closed afterwards. Output: logs/e2e/.
# Both games run muted, from their own test data folders (never the demo's or your own):
#   KART64X_MK64_HOME  SpaghettiKart data folder (default build/test-mk64-home, gGameMasterVolume 0)
#   KART64X_SM64_SAVE  sm64coopdx save/config folder (default build/test-sm64-save, all volumes 0)
set -uo pipefail

readonly ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly OUT="$ROOT/logs/e2e"
readonly SM64_LOG="$ROOT/logs/sm64.log"
readonly MK64_LOG="$ROOT/logs/mk64.log"
readonly TIMEOUT_TICKS=180   # 0.5 s each
readonly MK64_HOME="${KART64X_MK64_HOME:-$ROOT/build/test-mk64-home}"
readonly SM64_SAVE="${KART64X_SM64_SAVE:-$ROOT/build/test-sm64-save}"
readonly MK64_SEED_CONFIG="$ROOT/build/mk64-demo-home/spaghettify.cfg.json"
readonly MK64_O2R="$ROOT/external/SpaghettiKart/build-cmake/mk64.o2r"

# SpaghettiKart: seed from the demo config (controller mappings, options) once, then force the
# master volume to 0 on every run. gGameMasterVolume scales MK64's audio and the door sound.
mute_mk64_home() {
    mkdir -p "$MK64_HOME"
    [[ -e "$MK64_HOME/mk64.o2r" ]] || ln -sfn "$MK64_O2R" "$MK64_HOME/mk64.o2r"
    python3 -I - "$MK64_HOME/spaghettify.cfg.json" "$MK64_SEED_CONFIG" <<'PY'
import json, os, sys
path, seed = sys.argv[1], sys.argv[2]
source = path if os.path.exists(path) else seed
config = json.load(open(source)) if os.path.exists(source) else {}
config.setdefault("CVars", {})["gGameMasterVolume"] = 0.0
with open(path, "w") as file:
    json.dump(config, file, indent=4)
PY
}

# sm64coopdx: standby mode reads sm64config.txt from the save path but never writes it.
mute_sm64_save() {
    mkdir -p "$SM64_SAVE"
    python3 -I - "$SM64_SAVE/sm64config.txt" <<'PY'
import os, sys
path = sys.argv[1]
muted = ("master_volume", "music_volume", "sfx_volume", "env_volume")
lines = open(path).read().splitlines() if os.path.exists(path) else []
kept = [line for line in lines if line.split(" ", 1)[0] not in muted]
with open(path, "w") as file:
    file.write("\n".join(kept + [f"{name} 0" for name in muted]) + "\n")
PY
}

mute_mk64_home
mute_sm64_save

mkdir -p "$OUT"
find "$OUT" -name '*.png' -delete
# Stale logs from an earlier run would satisfy the SHOWN check immediately.
rm -f "$SM64_LOG" "$MK64_LOG"

KART64X_MK64_HOME="$MK64_HOME" KART64X_SM64_SAVE="$SM64_SAVE" \
    KART64X_DEV_BOOT=1 KART64X_DEV_DOOR=1 KART64X_DEV_DRIVE=1 \
    "$ROOT/scripts/run-legacy.sh" >"$OUT/run-demo.out" 2>&1 &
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
        echo "run-legacy.sh exited early"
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

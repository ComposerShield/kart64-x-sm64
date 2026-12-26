#!/usr/bin/env bash
# Build both ports and generate the ROM-derived kart64x assets.
# Prerequisite: US ROMs in roms/ (see roms/README.md).
set -euo pipefail

readonly ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly MK64_DIR="$ROOT/external/SpaghettiKart"
readonly SM64_DIR="$ROOT/external/sm64coopdx"
readonly MK64_BUILD="$MK64_DIR/build-cmake"
readonly MK64_O2R="$MK64_BUILD/mk64.o2r"
readonly KART_MOD_DIR="$SM64_DIR/mods/kart64x"

echo "== Checking prerequisites"
python3 -I "$ROOT/tools/verify_roms.py"
for tool in brew cmake ninja gmake pkg-config sdl2-config clang++ git; do
    if ! command -v "$tool" >/dev/null; then
        echo "Missing $tool. See README.md for the macOS prerequisites." >&2
        exit 1
    fi
done
pkg-config --exists glew || { echo "Missing GLEW. Run brew install glew." >&2; exit 1; }

echo "== Preparing forks and nested submodules"
"$ROOT/scripts/bootstrap.sh"

echo "== Building SpaghettiKart (MK64)"
if [[ ! -f "$MK64_BUILD/build.ninja" ]]; then
    cmake -S "$MK64_DIR" -B "$MK64_BUILD" -GNinja \
        -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DCMAKE_BUILD_TYPE=Release -DENABLE_VCPKG=ON
fi
cmake --build "$MK64_BUILD" -j

readonly MK64_ROM="$ROOT/roms/mk64.us.z64"
if [[ ! -f "$MK64_O2R" || "$MK64_ROM" -nt "$MK64_O2R" || "${KART64X_REEXTRACT:-0}" == 1 ]]; then
    echo "== Extracting MK64 assets"
    if ! git -C "$MK64_DIR" diff --quiet -- include/assets; then
        echo "Save your changes in SpaghettiKart/include/assets before re-extracting." >&2
        exit 1
    fi
    cp "$MK64_ROM" "$MK64_DIR/baserom.us.z64"
    cmake --build "$MK64_BUILD" --target ExtractAssets
    # Torch rewrites these generated headers in a different order; keep the tree clean.
    git -C "$MK64_DIR" checkout -- include/assets
fi

echo "== Generating kart64x assets from mk64.o2r"
python3 -I "$ROOT/tools/extract_all.py" --mod-dir "$KART_MOD_DIR"

echo "== Rendering SM64's door-opening sound for MK64"
readonly SM64_ROM="$ROOT/roms/sm64.us.z64"
readonly DOOR_SOUND="$ROOT/build/kart64x/sm64-door-open.wav"
python3 -I "$ROOT/tools/extract_door_sound.py" --rom "$SM64_ROM" --out "$DOOR_SOUND"

echo "== Building sm64coopdx (SM64)"
gmake -C "$SM64_DIR" OSX_BUILD=1 -j

echo "== Building the shared engines and Kart64x.app"
"$ROOT/scripts/build-engines.sh"
"$ROOT/scripts/package.sh"
echo "== Done. Run scripts/run-demo.sh or open build/Kart64x.app"

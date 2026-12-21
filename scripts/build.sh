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

echo "== Checking ROMs"
python3 -I "$ROOT/tools/verify_roms.py"

echo "== Building SpaghettiKart (MK64)"
if [[ ! -f "$MK64_BUILD/build.ninja" ]]; then
    cmake -S "$MK64_DIR" -B "$MK64_BUILD" -GNinja \
        -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DCMAKE_BUILD_TYPE=Release -DENABLE_VCPKG=ON
fi
cmake --build "$MK64_BUILD" -j

if [[ ! -f "$MK64_O2R" ]]; then
    echo "== Extracting MK64 assets"
    cp "$ROOT/roms/mk64.us.z64" "$MK64_DIR/baserom.us.z64"
    cmake --build "$MK64_BUILD" --target ExtractAssets
    # Torch rewrites these generated headers in a different order; keep the tree clean.
    git -C "$MK64_DIR" checkout -- include/assets
fi

echo "== Generating kart64x assets from mk64.o2r"
python3 -I "$ROOT/tools/extract_all.py" --mod-dir "$KART_MOD_DIR"

echo "== Building sm64coopdx (SM64)"
gmake -C "$SM64_DIR" OSX_BUILD=1 -j

echo "== Done. Run the demo with: scripts/run-demo.sh"

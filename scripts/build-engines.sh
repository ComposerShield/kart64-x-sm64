#!/usr/bin/env bash
# Run after the two standalone targets. Reuse the native SDL2 archive from vcpkg
# so both engines and the host have exactly one event queue and device registry.
set -euo pipefail
cd "$(dirname "$0")/.."
mk=external/SpaghettiKart
arch=$(uname -m)
archive="$mk/build-cmake/vcpkg_installed/${arch/x86_64/x64}-osx/lib/libSDL2.a"
mkdir -p build/host
clang -dynamiclib -Wl,-force_load,"$archive" \
    -framework Cocoa -framework CoreVideo -framework IOKit -framework CoreAudio \
    -framework CoreHaptics -framework ForceFeedback -framework AudioToolbox \
    -framework Carbon -framework GameController -framework Metal -framework CoreFoundation \
    -framework CoreGraphics -framework QuartzCore -framework Foundation -framework AVFoundation \
    -liconv -install_name @rpath/libSDL2.dylib -o build/host/libSDL2.dylib
(cd "$mk" && python3 script/build-host.py)
gmake -C external/sm64coopdx OSX_BUILD=1 embedded -j

# Keep the dependencies relocatable, including the transitive libjuice dependency.
libs=external/sm64coopdx/build/us_pc/sm64coopdx.app/Contents/MacOS
cp -f "$libs"/{libcoopnet,discord_game_sdk,libGLEW}.dylib "$libs"/libjuice.*.dylib build/host/
cd build/host
chmod u+w libGLEW.dylib
install_name_tool -id @rpath/libGLEW.dylib libGLEW.dylib
glew=$(otool -L libSM64.dylib | awk '/libGLEW.*dylib/ { print $1 }')
install_name_tool -change "$glew" @rpath/libGLEW.dylib libSM64.dylib
codesign -fs - libGLEW.dylib
codesign -fs - libSM64.dylib

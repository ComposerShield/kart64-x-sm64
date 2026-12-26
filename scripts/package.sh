#!/usr/bin/env bash
# Assemble a local, self-contained game from the standalone resources and dylibs.
set -euo pipefail
cd "$(dirname "$0")/.."
mk=external/SpaghettiKart/build-cmake
sm=external/sm64coopdx/build/us_pc/sm64coopdx.app/Contents/Resources
arch=$(uname -m)
stage=$(mktemp -d build/package.XXXXXXXX)
trap 'rm -rf "$stage"' EXIT
app="$stage/Kart64x.app"
contents="$app/Contents"
resources="$contents/Resources"
mkdir -p "$contents"/{Frameworks,MacOS,Resources}
cp host/Info.plist "$contents/"
cp -f build/host/{libSpaghettiKart,libSM64,libSDL2,libGLEW,libcoopnet,discord_game_sdk}.dylib \
    build/host/libjuice.*.dylib "$contents/Frameworks/"
cp "$mk"/SpaghettiKart.app/Contents/Resources/{SpaghettiKart.icns,spaghetti.o2r} \
    "$mk/mk64.o2r" roms/sm64.us.z64 build/kart64x/sm64-door-open.wav "$resources/"
cp -R "$sm"/{dynos,lang,mods,palettes} "$resources/"
clang++ -std=c++17 -Wall -Wextra -O2 -framework Cocoa \
    -I"$mk/vcpkg_installed/${arch/x86_64/x64}-osx/include/SDL2" \
    host/main.mm build/host/libSDL2.dylib -Wl,-rpath,@executable_path/../Frameworks \
    -o "$contents/MacOS/Kart64x"
# Relinking the SM64 target directly can restore the Homebrew GLEW path.
engine="$contents/Frameworks/libSM64.dylib"
glew=$(otool -L "$engine" | awk '/libGLEW.*dylib/ { print $1 }')
if [[ "$glew" != @rpath/libGLEW.dylib ]]; then
    install_name_tool -change "$glew" @rpath/libGLEW.dylib "$engine"
fi
for lib in "$contents"/Frameworks/*.dylib; do
    if otool -L "$lib" | grep -E '^[[:space:]]+/(opt|Users|usr/local)/'; then
        echo "Non-relocatable dependency in $lib" >&2
        exit 1
    fi
    codesign -fs - "$lib"
done
codesign -fs - "$app"
codesign --verify --deep --strict "$app"
if [[ -d build/Kart64x.app ]]; then
    mv build/Kart64x.app "$stage/previous.app"
fi
mv "$app" build/

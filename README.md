# Kart64x

Have you ever wished you could enter Peach's Castle in Mario Kart 64? Well now you can.

Drive off Royal Raceway after the big jump, through Peach’s front door and into the castle. Kart64x runs [SpaghettiKart](https://github.com/HarbourMasters/SpaghettiKart) and [sm64coopdx](https://github.com/coop-deluxe/sm64coopdx) in one macOS app, process and window.

![Mario driving his kart across the sun mosaic in the lobby of Peach’s Castle](docs/castle-drive.jpg)

## Build and run on macOS

Start with a **plain Git clone**. Leave submodule setup to the build script. The pinned crossover commits live in this repository’s [Git bundles](forks/), so a recursive clone from the upstream remotes alone can fail.

You’ll need Xcode, Homebrew and your own US dumps at `roms/mk64.us.z64` and `roms/sm64.us.z64`. See [ROM setup](roms/README.md) for byte order and checksums. From the project root, run these two commands. Skip the first if the dependencies are already installed.

```sh
brew install cmake ninja make pkg-config glew sdl2 python
scripts/build.sh && open build/Kart64x.app
```

The script checks both ROMs, fetches missing submodules, restores the pinned forks, extracts assets, builds both engines and signs the local app. Allow about 20 minutes for the first build. Rebuild after source changes with `scripts/build.sh`.

For subsequent runs, double-click **Kart64x.app** in `build/` or use `scripts/run-demo.sh` for terminal logs. The app contains your SM64 ROM and extracted game assets. Keep it private. Saves and settings live under `~/Library/Application Support/Kart64x/`, separate from the standalone ports.

## Play

- With a gamepad, choose Grand Prix, one player, Mario and Royal Raceway. Take the path on the right after the big jump and drive into the castle. The wrong-way warning is expected.
- In the castle, hold A for gas, B to brake and reverse, and R to hop. Steer with the stick. Drive into doors to open them.
- Enter the Bob-omb Battlefield room and take the ramp into the painting. Press A at act select.

## Developer shortcuts

| Environment variable | Effect |
|---|---|
| `KART64X_DEV_BOOT=1` | Boot into a Royal Raceway GP as Mario |
| `KART64X_DEV_DOOR=1` | Start just short of the castle door |
| `KART64X_DEV_DRIVE=1` | Hold the throttle |
| `KART64X_DATA=/path/to/folder` | Use a separate save and config directory |
| `KART64X_REEXTRACT=1` | Force MK64 asset extraction during the build |

Run `python3 tools/test-host.py` after building to drive through the door unattended with temporary saves and muted audio. It checks the castle transition, clean quit and app signature. The trace goes to `logs/test-host.log`. In SM64, type `/kartdev help` in chat for mod commands.

## How the handoff works

The [host](host/main.mm) loads both dylibs from the app’s Frameworks directory. Each exports only [Kart64xGetAPI](host/engine.h). SM64 preloads the castle in a hidden SDL window and suspends. MK64 borrows that window, creates a separate OpenGL context and runs until the door wipe reaches black. The host suspends MK64 and restores SM64’s context for the arrival animation. Only the active engine processes gameplay frames. The handoff is one-way.

For comparison, `scripts/run-legacy.sh` and `tools/e2e_handoff_test.sh` still use the [two-process socket protocol](docs/handoff-protocol.md). Both standalone apps are built alongside the host.

### Updating a fork

The build leaves existing developer checkouts in place. When changing a fork, commit inside it first. Stage its gitlink in this repository, run `scripts/snapshot-forks.sh`, then stage the refreshed files under `forks/` and commit them with the gitlink. The bundles contain only Git history since the public base revisions. Keep ROMs, extracted assets and build products out of Git.

## Recording

Run `scripts/record-demo.sh` to capture the app’s window and audio on the main display. The first run compiles the recorder with Swift. Give your terminal Screen Recording permission in System Settings under Privacy & Security. Quit the game or press Ctrl-C to finish.

Recordings go to `recordings/` as HEVC video with AAC audio. Set `KART64X_RECORD_CODEC=h264` for H.264. See `logs/record.log` for capture diagnostics.

## License and disclaimer

Kart64x is an unofficial, noncommercial fan project created for fun. It is not affiliated with or endorsed by Nintendo. All trademarks, characters, and game assets belong to their respective owners.

The [Kart64x Noncommercial License](LICENSE) covers original Kart64x code. You can build and play for personal use, modify the code, and contribute improvements. You can also share original or modified source for free with credit under the license terms. Commercial use and distribution of compiled builds are outside the license. Upstream code and third-party materials remain subject to their own terms.

This repository includes no ROMs. Supply your own legally obtained copies of both games. Keep the built app private because it contains your SM64 ROM and extracted game assets.

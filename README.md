# kart64-x-sm64

Drive Mario's kart out of Mario Kart 64 and into Super Mario 64. In a Royal Raceway Grand Prix, leave the track after the big jump, drive up to Peach's Castle and into its front door. SM64's door wipe closes the screen, and you arrive in SM64's castle still in the kart. Drive through the Bob-omb Battlefield door, up the Royal Raceway ramp, into the painting, and run over a Goomba.

Two games run as two processes: [SpaghettiKart](https://github.com/HarbourMasters/SpaghettiKart) (MK64) and [sm64coopdx](https://github.com/coop-deluxe/sm64coopdx) (SM64). SM64 waits hidden in the background and takes over when MK64 reaches the door. See `docs/handoff-protocol.md`.

## Setup

1. Put your own **US** ROM dumps in `roms/` (see `roms/README.md`) and check them with `python3 -I tools/verify_roms.py`.
2. Build everything with `scripts/build.sh`. The first build takes about 20 minutes (MK64's dependencies); after that it takes seconds.

The ports are local forks on a `crossover` branch inside `external/`. Their commits exist only in this checkout, so copy the folder as-is to move it; a fresh clone can't fetch them.

## Play

```
scripts/run-demo.sh
```

Use a gamepad: both games read it.

- **MK64:** pick Grand Prix, 1 player, Mario, and Royal Raceway. After the big jump, a path on the right leads up to the castle. Drive into the front door. "Wrong way" is expected on the way there.
- **SM64 (in the kart):** A is gas, B brakes and then reverses, the stick steers, and R hops. Doors open as you drive into them. In the Bob-omb Battlefield room, drive up the ramp to launch into the painting. On act select press A as usual.

To record with another tool, use display capture (not window capture): the two games are separate windows at the same position.

## Recording the demo video

```
scripts/record-demo.sh
```

This starts a screen recorder, waits until it is capturing, and then runs `scripts/run-demo.sh` (it takes the same arguments and env vars). Play as usual. When you quit SM64, or press Ctrl-C, the recording stops and the script prints the file path.

- **What's captured:** the main display at full Retina resolution and 60 fps, with only the two games' windows and the two games' audio. The menu bar, the cursor, notifications, other apps and other apps' sound (music, calls) are left out. The video covers MK64, the door handoff and SM64 in one file.
- **Where it goes:** `recordings/kart64x-demo-<date>-<time>.mov` (gitignored): HEVC video, AAC 48 kHz stereo audio. `KART64X_RECORD_CODEC=h264` writes H.264 instead. The recorder's log is `logs/record.log`.
- **Sound:** the games play at your normal demo volume (unmuted), and that is what the file records. The system volume doesn't affect the recording.
- The first run builds the recorder with `swiftc`. Your terminal app needs Screen Recording permission (System Settings > Privacy & Security > Screen & System Audio Recording). If it is missing, the script stops before the games start.

## Dev shortcuts

| Env var | Effect |
|---------|--------|
| `KART64X_DEV_BOOT=1` | MK64 boots straight into a Royal Raceway GP as Mario |
| `KART64X_DEV_DOOR=1` | Places the kart just short of the castle door |
| `KART64X_DEV_DRIVE=1` | Holds the throttle |

- `tools/e2e_handoff_test.sh` runs the whole handoff unattended and saves screenshots to `logs/e2e/`.
- In SM64, `/kartdev help` in chat lists the kart mod's dev commands.
- `KART64X_REEXTRACT=1 scripts/build.sh` forces the MK64 assets to be extracted again.

Nothing derived from the ROMs is committed. `roms/`, the `.o2r` files, the generated mod assets and `build/kart64x/sm64-door-open.wav` (SM64's door-opening sound, which MK64 plays as the castle door opens) are all gitignored.

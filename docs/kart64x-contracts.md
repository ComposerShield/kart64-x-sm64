# kart64x contracts between tasks

Shared interfaces so the SM64-side tasks (standby, sprite, kart mod) and the asset extractor can be built in parallel.

## Mod location

The gameplay mod lives in the sm64coopdx fork at `mods/kart64x/` (entry `main.lua`). The Kart64x host enables it when preloading the castle.

**ROM-derived files are never committed.** `tools/extract_*.py` (superproject) generates them from `mk64.o2r` into these gitignored paths inside the mod folder:

| Path (under `mods/kart64x/`)        | Producer | Consumer | Content |
|-------------------------------------|----------|----------|---------|
| `kart/mario_kart_sprites.k64s`      | T5       | T6 (C)   | Mario's kart sprite frames, see format below |
| `kart/kart_shadow.k64i`             | T5       | T6 (C)   | MK64's kart shadow (`kart_shadow`, 64×64 I8), see format below |
| `actors/kart64x_ramp/`              | T5       | T7 (Lua) | DynOS actor sources: `geo.inc.c`, `model.inc.c`, `collision.inc.c`, textures. Geo `kart64x_ramp_geo`, collision `kart64x_ramp_collision` |
| `sound/kart64x_engine.aiff`         | T5       | T7 (Lua) | Mario's engine loop: 16-bit mono AIFF, 26800 Hz, exactly one seamless loop (`.aiff` is on coopdx's mod-audio whitelist; WAV isn't) |

The fork's `mods/kart64x/.gitignore` lists those four paths, plus `actors/*.bin` and `actors/*.col`: DynOS compiles actor sources into binaries next to the actor folder, and those embed the ROM textures.

## SM64 door-opening sound for MK64: `build/kart64x/sm64-door-open.wav`

SM64's `SOUND_GENERAL_OPEN_WOOD_DOOR`. When Mario goes through a warp door, the door plays it the moment it starts opening (door frame 0, `play_door_open_noise`). The door's close sound would only come at frame 70, and the warp has finished by then. MK64 plays this WAV when its castle door starts opening. `tools/extract_door_sound.py` renders it from `roms/sm64.us.z64` (`scripts/build.sh` runs it). Like everything ROM-derived it is gitignored (`build/`) and never committed.

- **Format:** RIFF WAV, PCM signed 16-bit little-endian, mono, 32000 Hz (SM64's output rate). About 1.03 s, with no loop and the trailing silence trimmed.
- **Content:** the sound as SM64's US sound player renders it: the layer script's two notes on bank 0x04, both semitone 39. The first is instrument 1 at velocity 100 for 0.25 s; then `layer_setinstr 2` switches to instrument 2 at velocity 60 for 0.75 s. Each plays at its pitch, with its instrument's ADSR envelope and release, and SM64's volume formula for a centred sound at channel volume 1. Plain playback at gain 1.0 and the declared rate sounds like SM64 at full volume. The castle's reverb is not included.
- **Consumer:** SpaghettiKart opens the file named by the env var `KART64X_DOOR_SOUND`, which the host sets to the bundled WAV, and plays it as-is through an SDL audio device.

## Kart sprite file: `mario_kart_sprites.k64s`

Little-endian.

| Offset | Type      | Value |
|--------|-----------|-------|
| 0      | char[4]   | `K64S` |
| 4      | u16       | version = 1 |
| 6      | u16       | frame count (321) |
| 8      | u16       | wheel variants (4) |
| 10     | u16       | width (64) |
| 12     | u16       | height (64) |
| 14     | u16       | reserved = 0 |
| 16     | u8[]      | pixels: for frame 0..N-1, for wheel 0..W-1, `width*height` RGBA8888 pixels, row-major, top row first |

Frame `f` and wheel `w` match MK64's `mario_kart_frame{f:03}_wheel{w}` textures with Mario's body and wheel palettes already applied. Transparent texels have alpha 0.

## Kart shadow file: `kart_shadow.k64i`

Little-endian.

| Offset | Type      | Value |
|--------|-----------|-------|
| 0      | char[4]   | `K64I` |
| 4      | u16       | version = 1 |
| 6      | u16       | width (64) |
| 8      | u16       | height (64) |
| 10     | u16       | format = 1 (I8) |
| 12     | u8[]      | `width*height` intensities, row-major, top row first (row 0 is the kart's nose) |

The sprite code draws it MK64's way (`render_player_shadow`): black with alpha = intensity, flat on the floor under the kart, 1 unit up and 2 units toward the camera (MK64 units), shrinking 2% per unit the kart is in the air. Without the file an error is logged and Mario's round shadow is drawn instead; `KART64X_SHADOW` can point at a file elsewhere.

## Ramp actor

Model space: the low edge of the ramp is centred on the origin, the ramp rises toward **+Z**, and its base sits on y = 0. Units are SM64 units at MK64's native scale (the Lua side scales it). T5 reports the ramp's length (Z), width (X) and height (Y) in its final report and in a comment at the top of `collision.inc.c`.

## Lua API added by the sprite task (T6)

Exposed through the sm64coopdx Lua autogen, so they exist as globals in mods:

| Function | Meaning |
|----------|---------|
| `kart_sprite_set_enabled(enabled: boolean)` | Draw the local Mario as the kart sprite (Mario's body and round shadow hidden; MK64's kart shadow drawn instead). Off by default. |
| `kart_sprite_set_steer(steer: number)` | -1 full left … +1 full right; picks MK64's turn-lean frames. |
| `kart_sprite_set_scale(scale: number)` | World size multiplier for the sprite (1.0 = MK64's kart at 300 SM64 units wide: one MK64 unit = 300 / 13.5 SM64 units). |

The wheel animation is driven internally from `gMarioStates[0].forwardVel`. The kart mod calls these behind `if kart_sprite_set_enabled then … end` guards, so it runs before T6 is merged.

## Dev isolation

Each worktree runs its own build with its own save folder:
`--savepath <worktree>/.devsave --configfile <worktree>/.devsave/sm64config.txt`. Put a copy of `roms/sm64.us.z64` in `.devsave/` (any `.z64` name works; it's copied to `baserom.us.z64`). Use a socket path unique to the task (`/tmp/kart64x-<task>.sock`).

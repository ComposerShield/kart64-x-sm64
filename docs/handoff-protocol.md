# Legacy MK64 → SM64 socket handoff

This document covers the standalone comparison build. The packaged game uses
the in-process [engine API](../host/engine.h) described in the [README](../README.md).

Two processes: **SpaghettiKart** (MK64, the client) and **sm64coopdx** (SM64, the server). SM64 is started first and waits, already loaded and hidden. When the kart drives into Peach's Castle door on Royal Raceway, MK64 plays SM64's door wipe to black and SM64 takes over in the same screen rectangle.

All log lines from either side that relate to this protocol start with `[kart64x]`.

## Processes and environment

`scripts/run-legacy.sh` does, in order:

1. Starts sm64coopdx with `--standby <socket-path>` (default `/tmp/kart64x.sock`) and the bundled `kart64x` mod enabled.
2. Waits until sm64coopdx prints the line `[kart64x] READY` on stdout (timeout 60 s → abort).
3. Starts SpaghettiKart with `KART64X_SOCK=<socket-path>` in its environment.

| Variable / flag              | Side  | Meaning |
|------------------------------|-------|---------|
| `--standby <path>`           | SM64  | Standby mode: listen on Unix socket `<path>`, hidden window, game held until `GO`. |
| `KART64X_SOCK=<path>`        | MK64  | Enables crossover mode and names the socket. Unset → MK64 behaves as vanilla SpaghettiKart. |
| `KART64X_DEV_BOOT=1`         | MK64  | Dev only: boot straight into a Royal Raceway Grand Prix as Mario. |
| `KART64X_DEV_DOOR=1`         | MK64  | Dev only: once the race starts, place the kart just short of the castle door. |

Both processes set `SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1` so the gamepad keeps working whichever window macOS considers focused.

## Windows

In crossover mode MK64 uses a **borderless window covering its display**, with the menu bar and Dock hidden (not macOS native fullscreen, which would put it in its own Space and make the swap animate). SM64 matches the rectangle MK64 sends with `GO` and hides the menu bar and Dock once it is active. Record with display capture.

## Socket messages

Unix-domain stream socket. SM64 listens; MK64 connects. Messages are ASCII lines ending in `\n`.

| Direction   | Message                | When |
|-------------|------------------------|------|
| MK64 → SM64 | `HELLO 1`              | Right after connecting. `1` is the protocol version. |
| SM64 → MK64 | `READY` or `LOADING`   | Reply to `HELLO`. `LOADING` means the castle isn't loaded yet; MK64 sends `HELLO` again every 100 ms until `READY`. |
| MK64 → SM64 | `GO <x> <y> <w> <h>`   | MK64's screen is fully black. Integers, SDL window position and size in screen points (top-left origin). |
| SM64 → MK64 | `SHOWN`                | SM64's window is at that rectangle, on top, and has presented its first (black) frame. |

MK64 connects when the race starts (so connection problems show up early in the log), not at the door.

## Sequence

1. **Standby (SM64).** Boot without intro, menus or loading screen; load `LEVEL_CASTLE` area 1; keep the window hidden; run no game logic and ignore input; render black. Print `[kart64x] READY`.
2. **Trigger (MK64).** On Royal Raceway, when `gPlayerOne->pos` enters the trigger box in front of the castle door (door quad centre ≈ (-3507, 30, -531); X is negated in mirror mode):
   - freeze the race: player input ignored, race timers and Lakitu stop; CPUs may keep driving under the wipe;
   - fade the music out over the wipe;
   - play the **SM64 door wipe** (below).
3. **Black (MK64).** When the wipe reaches radius 0, hold full black, send `GO`, wait for `SHOWN`, call `yieldActivationToApplication:` toward SM64 (PID from `LOCAL_PEERPID`), hide the window and exit with code 0. If SM64 is connected but `SHOWN` doesn't arrive within 2 s of `GO`, MK64 exits anyway so two windows never stay up.
4. **Take over (SM64).** On `GO`: make the window borderless at the given rectangle, present black (before the window is ordered in, so macOS never shows a stale frame from the hidden boot), show it, raise it (`orderFrontRegardless`, activate), present black again, send `SHOWN`. Then perform the vanilla castle-grounds-main-door → castle-inside warp, so Mario spawns with `MARIO_SPAWN_DOOR_WARP` and SM64's own `WARP_TRANSITION_FADE_FROM_CIRCLE` (16 frames). Until that circle has started, SM64 presents black instead of rendering, so nothing but black reaches the screen between `SHOWN` and the iris. The `kart64x` mod switches Mario into `ACT_KART` on spawn. Input is enabled from this point.

If `KART64X_SOCK` is set but the socket can't be reached at the trigger, MK64 logs `[kart64x] handoff failed: <reason>`, finishes the wipe, holds black for 1 s, then unfreezes and continues the race (no crash, no exit).

## The SM64 door wipe (what MK64 reproduces)

Source: `external/sm64coopdx/src/game/level_update.c` (`WARP_OP_WARP_DOOR`) and `src/game/area.c` (`play_transition`), `src/game/screen_transition.c` (`render_textured_transition`).

- Type `WARP_TRANSITION_FADE_INTO_CIRCLE`, black, **20 frames at 30 Hz** (0x14).
- A circular hole, **centred on the screen** (SM64 always centres it; it doesn't follow Mario), shrinks from `GFX_DIMENSIONS_FULL_RADIUS` to 0; outside the hole is black.
- The radius per frame follows SM64's `sTransitionColorFadeCount` easing table and `calc_tex_transition_radius`; port that math rather than approximating it.
- SM64 draws the hole edge with the `texture_transition_circle_half` texture. MK64 has no SM64 assets, so draw the black area as a triangle ring (≥ 64 segments) from the circle edge to beyond the screen corners.

#!/usr/bin/env python3
"""Drive through the castle entrance in the bundled app and check clean quit."""
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
app = root / "build/Kart64x.app"
log = root / "logs/test-host.log"
log.parent.mkdir(exist_ok=True)
env = {k: v for k, v in os.environ.items() if not k.startswith("KART64X_")}
with tempfile.TemporaryDirectory(prefix="Kart64x test ") as tmp:
    data = Path(tmp)
    (data / "MK64").mkdir()
    (data / "SM64").mkdir()
    (data / "MK64/spaghettify.cfg.json").write_text('{"CVars":{"gGameMasterVolume":0.0}}')
    (data / "SM64/sm64config.txt").write_text(
        "master_volume 0\nmusic_volume 0\nsfx_volume 0\nenv_volume 0\n"
    )
    env.update(KART64X_DATA=tmp, KART64X_TEST_HANDOFF="1", KART64X_DEV_BOOT="1",
               KART64X_DEV_DOOR="1", KART64X_DEV_DRIVE="1")
    with log.open("w") as output:
        result = subprocess.run([app / "Contents/MacOS/Kart64x"], env=env, cwd=tmp,
                                stdout=output, stderr=subprocess.STDOUT, timeout=90)
    trace = log.read_text(errors="replace")
    if "arrival circle never started" in trace:
        raise SystemExit(f"Castle arrival failed, see {log}")
    for marker in ("[kart64x] READY", "[host] MK64 running", "[host] SM64 active",
                   "[kart64x] handoff: covered", "[host] handoff test complete"):
        if marker not in trace:
            raise SystemExit(f"Missing {marker} (exit {result.returncode}), see {log}")
        trace = trace.split(marker, 1)[1]
    result.check_returncode()
subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
print(f"Castle handoff and quit passed. See {log}")

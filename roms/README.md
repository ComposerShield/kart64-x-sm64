# ROMs (not committed)

Put your own US dumps here, in any byte order (.z64/.n64/.v64):

| File            | Game                      | Required z64 SHA1                          |
|-----------------|---------------------------|--------------------------------------------|
| `mk64.us.z64`   | Mario Kart 64 (USA)       | `579c48e211ae952530ffc8738709f078d5dd215e` |
| `sm64.us.z64`   | Super Mario 64 (USA)      | `9bef1128717f958171a4afac3ed78ee2bb4e86ce` |

Convert a byte-swapped dump: `python3 -I tools/rom_to_z64.py in.n64 roms/mk64.us.z64`
Check both: `python3 -I tools/verify_roms.py`

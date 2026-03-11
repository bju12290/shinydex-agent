# SESSION_STATE

## Project
Local automation runner for emulator-driven Pokemon shiny hunting (Gen 3 / mGBA-first). Python orchestrates run lifecycle, artifacts, and storage. Lua workers own all emulator input sequences and per-attempt timing. The two layers communicate over TCP sockets.

## Current Goal
Random encounter hunting stable and merged. No open problems. Next milestone: shiny catch sequence (Milestone 3 completion).

## Current Architecture

- `scripts/mgba/random_encounter_worker.lua` — flee-and-continue loop. `walk_until` holds B + alternates two directions until `firered_in_wild_battle` fires. Includes `home_zone_check` / `home_zone_correct` stages for autonomous drift correction.
- `src/shinydex_agent/config/models.py` — `RandomEncounterConfig`: `route_actions`, `max_flee_attempts`, `home_tile`, `tap_interval_frames`. `HomeTileConfig(x, y)`.
- `presets/gen3/firered_random_encounter.yaml` — live preset; set `home_tile` to a grass tile for drift correction.
- `src/shinydex_agent/methods/random_encounter_lua.py` — TCP client; encodes `route_actions` and `home_tile_x`/`home_tile_y` into the ATTEMPT command.
- `scripts/dev/pointer_probe.lua` — probe server; `READ_POS` command reads gSaveBlock1.pos via IWRAM pointer for tile coord verification.
- `src/shinydex_agent/methods/pointer_probe_client.py` — `read_pos()` method for the above.

## Constraints
- Lua owns all input timing; do not move walk logic into Python.
- Text-speed FAST assumed throughout; flee buffer values are tuned for it.
- mGBASocketServer.lua must always be the first loaded script.
- ROM filename: `roms/pokemon_firered_us.gba` (no spaces).
- Run tests with: `.venv/Scripts/python.exe -m pytest tests/`
- `walk_until` tap_interval_frames must be coprime with 16 (walk speed in frames/tile). 17 is the current default.

## Open Problems
None.

## Recent Changes
- Implemented full flee-and-continue loop in `random_encounter_worker.lua` (replaces loadstate-per-attempt).
- Wired `gBattleMainFunc` checkpoints (0x03004F84) for flee stage transitions.
- Fixed dropped walk inputs: changed `tap_interval_frames` default 20→17 (LCM collision fix).
- Implemented `home_tile` autonomous drift correction in Lua worker: after each flee + every 300 walk frames, reads gSaveBlock1.pos via 0x03005008 and walks back to home tile at run speed. Verified stable over ~600 attempts.
- Added `probe-pos` CLI command + `READ_POS` handler in pointer_probe.lua for tile coord verification.
- `shinydex init --preset` and `--list-presets` flags shipped (CT-7).

## Next Step
Shiny catch sequence (Milestone 3). When `is_shiny=true` is returned by the Lua worker, the agent needs to execute a catch sequence rather than flee.

Solution: Memory-read the Poke Balls pocket

  We already have gSaveBlock1Ptr working and read RAM routinely (HP, position,
  species). The Poke Balls pocket is a fixed-offset array of {item_id: u16,
  quantity: u16} structs inside gSaveBlock1. We read the pocket, scan for the
  first preferred ball with quantity > 0, get its slot index, navigate by that
  count of Down presses + A. Navigation is then 100% deterministic.

  Config would be something like:
  catch:
    preferred_balls: [Ultra Ball, Great Ball, Poke Ball]
    max_attempts: 10

  Fits perfectly with the existing pattern. The LLM sets preferred_balls at
  hunt-start and never touches it again.

Sequence:
  1. Worker returns is_shiny=true → Python tells Lua to run catch sequence instead
   of flee
  2. Lua: open BAG → navigate to Poke Balls tab → read pocket from RAM → find
  first preferred ball → throw
  3. Wait for catch result checkpoint (success / broke free / ran)
  4. Loop on broke free; fail gracefully if out of preferred balls
  5. On success: dismiss nickname prompt (no nickname for now), return caught
  result to Python
  6. Python stops the run, saves the result, screenshots

  The only new infrastructure needed is: the bag pocket memory layout + item IDs
  for FireRed, which we can discover the same way we found gBattleMainFunc
  (pointer probe or memory watch).

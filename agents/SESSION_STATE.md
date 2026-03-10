# SESSION_STATE

## Project
Local automation runner for emulator-driven Pokemon shiny hunting (Gen 3 / mGBA-first). Python orchestrates run lifecycle, artifacts, and storage. Lua workers own all emulator input sequences and per-attempt timing. The two layers communicate over TCP sockets.

## Current Goal
Fix dropped movement inputs during random encounter hunting. The `walk_until` loop in `random_encounter_worker.lua` occasionally misses directional inputs, causing the player to stop walking and never trigger a grass encounter.

## Current Architecture
Relevant to the current goal:

- `scripts/mgba/random_encounter_worker.lua` — the flee-and-continue loop. `walk_until` holds B + alternates two direction buttons until `firered_in_wild_battle` fires. This is where dropped inputs originate.
- `scripts/mgba/firered_utils.lua` — `firered_in_wild_battle` checkpoint predicate (reads cb2 == 0x08011114).
- `src/shinydex_agent/config/models.py` — `RandomEncounterConfig`: `route_actions`, `max_flee_attempts`, `walk_direction`, `tap_interval_frames`.
- `presets/gen3/firered_random_encounter.yaml` — live preset; tweak walk params here for quick iteration.
- `src/shinydex_agent/methods/random_encounter_lua.py` — TCP client; encodes `route_actions` into the ATTEMPT command sent to the Lua worker.

## Constraints
- Lua owns all input timing; do not move walk logic into Python.
- Text-speed FAST assumed throughout; flee buffer values are tuned for it.
- mGBASocketServer.lua must always be the first loaded script.
- ROM filename: `roms/pokemon_firered_us.gba` (no spaces).
- Run tests with: `.venv/Scripts/python.exe -m pytest tests/`

## Open Problems
- Root cause of dropped movement inputs not yet confirmed: could be tap_interval_frames too short, B-hold not being maintained across frames, or the alternating-direction logic releasing both buttons simultaneously for one frame.
- Dropped input consistently appears to occur on the 5th walking input. 4 tiles are moved successfully, the 5th  movement is ignored. 

## Recent Changes
- Implemented full flee-and-continue loop in `random_encounter_worker.lua` (replaces loadstate-per-attempt).
- Wired `gBattleMainFunc` checkpoints (0x03004F84) for flee stage transitions: flee_text_wait, flee_menu_wait, flee_result_wait.
- Added 30f/45f/30f fixed buffers after each checkpoint before sending input (text/menu/result stages).
- Confirmed `firered_battle_intro_ready` fires at frame ~269 of the 300f intro window (3-pass probe).
- `shinydex init --preset` and `--list-presets` flags shipped (CT-7).

## Next Step
Read `random_encounter_worker.lua` `walk_until` implementation and identify why inputs are being dropped. Likely starting points: tap_interval_frames value, how B is held across the alternation, and whether there is a one-frame gap between releasing one direction and pressing the next.

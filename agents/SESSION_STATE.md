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
- Player position drifts across attempts with no savestate to reset it (savestates are intentionally avoided to allow RNG advancement). Drift is bounded per flee sequence by `max_flee_attempts`, but accumulates long-term across the full hunt session.

## Recent Changes
- Implemented full flee-and-continue loop in `random_encounter_worker.lua` (replaces loadstate-per-attempt).
- Wired `gBattleMainFunc` checkpoints (0x03004F84) for flee stage transitions: flee_text_wait, flee_menu_wait, flee_result_wait.
- Added 30f/45f/30f fixed buffers after each checkpoint before sending input (text/menu/result stages).
- Confirmed `firered_battle_intro_ready` fires at frame ~269 of the 300f intro window (3-pass probe).
- `shinydex init --preset` and `--list-presets` flags shipped (CT-7).
- Root cause of dropped movement inputs identified: LCM(step_duration, tap_interval_frames) collision. Walk speed 16f/tile, old default 20f interval → LCM=80 → collision every 5 steps. Fixed: changed `walk_until` default tap_interval_frames from 20 to 17 (coprime with 16, pushes collision to every 17 steps).

## Next Step
Implement in-Lua position monitoring and home-zone correction for `random_encounter_worker.lua` to solve long-term position drift. After each flee, read player tile coords from FireRed RAM, compare against a configured home zone (valid grass tiles), and execute a correction walk if outside bounds. Zero LLM involvement, zero token cost — fully autonomous.

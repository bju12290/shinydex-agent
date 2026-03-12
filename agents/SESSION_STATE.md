# SESSION_STATE

## Project
Local automation runner for emulator-driven Pokemon shiny hunting (Gen 3 / mGBA-first). Python orchestrates run lifecycle, artifacts, and storage. Lua workers own all emulator input sequences and per-attempt timing. The two layers communicate over TCP sockets.

## Current Goal
Milestone 3 complete. Shiny catch sequence implemented and merged. Next: replace savestate error recovery with soft reset error recovery and make maintenance/healing logic a simple soft reset. Additionally fix the ball bag memory pointer bug by soft-resetting after a successful catch.

## Current Architecture

- `scripts/mgba/random_encounter_worker.lua` — flee-and-continue loop + full catch stage machine. `walk_until` holds B + alternates two directions until `firered_in_wild_battle` fires. `home_zone_check`/`home_zone_correct` for drift correction. Catch stages: `catch_text_wait → catch_text_buffer → catch_text_dismiss → catch_menu_wait → catch_menu_buffer → catch_nav_to_bag → catch_nav_to_bag_gap → catch_open_bag → catch_bag_open_wait → catch_pocket_nav → catch_slot_nav → catch_select_ball → catch_confirm_buffer → catch_confirm_yes → catch_throw_wait → catch_throw_buffer → catch_throw_dismiss → catch_post_dismiss_wait → catch_overworld_settle` (or `catch_dismiss_caught_flow` / `catch_broke_free → catch_retry_menu_buffer → catch_open_bag`). `CATCH_ALL_ENCOUNTERS` test flag at top of file.
- `src/shinydex_agent/config/models.py` — `CatchConfig(preferred_balls, max_throw_attempts)`; `RandomEncounterConfig.catch: Optional[CatchConfig]`. `HomeTileConfig(x, y)`.
- `src/shinydex_agent/methods/random_encounter_lua.py` — TCP client; encodes catch fields (`catch_enabled`, `catch_max_throw_attempts`, `catch_preferred_balls` as comma-separated Gen 3 item IDs). `BALL_NAME_TO_ITEM_ID` dict.
- `src/shinydex_agent/methods/random_encounter.py` — `EncounterAttemptResult` has `caught`, `catch_throws`, `catch_ball_id`. Emits `shiny_caught`/`shiny_catch_failed` timeline events.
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
- Replace savestate error recovery with soft reset error recovery
- No healing strategy for random encounter hunting is needed. Just soft reset if the pokemon gets below HP threshold. If the pokemon is shiny the agent should not soft reset if it hits the HP threshold.
- Fix bug: bag pointer location is saved after each battle. First battle + catch sequence runs fine. Following sequences start from the preferred ball and mess up ball selection. This is not super problematic, we will rarely be catching Pokemon (outside of early game, 1/8192. Won't happen often). All we need to do is save and soft-reset after a catch, as this should reset the bags pointer in memory.
  - Prerequesite: A save helper. The LLM will need this later, we'll need this again in the future. Saves will not be consistently timed based on save size so the logic might get a bit complex.

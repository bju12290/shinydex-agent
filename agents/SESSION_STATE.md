# SESSION_STATE

## Project
Local automation runner for emulator-driven Pokemon shiny hunting (Gen 3 / mGBA-first). Python orchestrates run lifecycle, artifacts, and storage. Lua workers own all emulator input sequences and per-attempt timing. The two layers communicate over TCP sockets.

## Current Goal
Milestone 5 prep complete. mGBA auto-restart wired into `shinydex run` and `shinydex plan --run`. 123 tests passing.

## Current Architecture

### Lua / Emulator
- `scripts/mgba/random_encounter_worker.lua` — flee-and-continue loop + full catch stage machine. `walk_until` holds B + alternates two directions until `firered_in_wild_battle` fires. `home_zone_check`/`home_zone_correct` for drift correction. Catch stages: `catch_text_wait → catch_text_buffer → catch_text_dismiss → catch_menu_wait → catch_menu_buffer → catch_nav_to_bag → catch_nav_to_bag_gap → catch_open_bag → catch_bag_open_wait → [catch_pocket_nav →] catch_slot_normalize → [catch_slot_nav →] catch_select_ball → catch_confirm_buffer → catch_confirm_yes → catch_throw_wait → catch_throw_buffer → catch_throw_dismiss → catch_post_dismiss_wait → catch_overworld_settle` (or `catch_dismiss_caught_flow` / `catch_broke_free → catch_retry_menu_buffer → catch_open_bag`). `CATCH_ALL_ENCOUNTERS` test flag at top of file (must be `false` before merge).
- `scripts/dev/pointer_probe.lua` — probe server; `READ_POS` command reads gSaveBlock1.pos via IWRAM pointer for tile coord verification.

### Python
- `src/shinydex_agent/cli.py` — `_derive_dev_restart_from_config` always returns all three workers (`mGBASocketServer.lua`, `soft_reset_starter_worker.lua`, `random_encounter_worker.lua`). `_restart_mgba(config)` helper: Windows-only, blocks until TCP workers reachable. `shinydex run` and `shinydex plan` gain `--no-restart` flag; `_restart_mgba` called before `Orchestrator.run()` unless skipped.
- `src/shinydex_agent/config/models.py` — `CatchConfig(preferred_balls, max_throw_attempts)`; `RandomEncounterConfig.catch: Optional[CatchConfig]`. `HomeTileConfig(x, y)`.
- `src/shinydex_agent/config/merge.py` — `merge_config_override(base, override_json)`: dumps base to dict, deep-merges override, re-validates via `AgentConfig.model_validate`. Invalid keys raise `ValidationError` early.
- `src/shinydex_agent/methods/random_encounter_lua.py` — TCP client; encodes catch fields (`catch_enabled`, `catch_max_throw_attempts`, `catch_preferred_balls` as comma-separated Gen 3 item IDs). `BALL_NAME_TO_ITEM_ID` dict.
- `src/shinydex_agent/methods/random_encounter.py` — `EncounterAttemptResult` has `caught`, `catch_throws`, `catch_ball_id`. Emits `shiny_caught`/`shiny_catch_failed` timeline events.
- `src/shinydex_agent/methods/pointer_probe_client.py` — `read_pos()` method for the above.
- `src/shinydex_agent/storage/models.py` — `ShinydexEntry` dataclass (id, game_id, species_id, pokemon_name, hunting_method, encounter_rate, priority, preset_name, config_override, location, caught, caught_run_id, caught_at).
- `src/shinydex_agent/storage/db.py` — `shinydex` table + `seed_shinydex`, `mark_caught`, `get_next_target`, `list_dex`, `get_dex_stats`.
- `src/shinydex_agent/core/orchestrator.py` — after `store_run`, calls `mark_caught` when `shiny_found=True` and `attempt.get("caught", True)` (soft_reset has no `caught` key, defaults True).
- `src/shinydex_agent/cli.py` — `init-dex`, `dex-status`, `plan`, `plan --run`.

### Data
- `data/obtainable/pokemon_firered_us.yaml` — 16-entry seed catalog: starters, legendaries, fossils, Beldum (soft reset), Pidgey/Rattata/Zubat/Ekans (random encounter). Random encounter entries carry `location` names; soft resets have `location: null`.

## Constraints
- Lua owns all input timing; do not move walk logic into Python.
- Text-speed FAST assumed throughout; flee buffer values are tuned for it.
- mGBASocketServer.lua must always be the first loaded script.
- ROM filename: `roms/pokemon_firered_us.gba` (no spaces).
- Run tests with: `.venv/Scripts/python.exe -m pytest tests/`
- `walk_until` tap_interval_frames must be coprime with 16 (walk speed in frames/tile). 17 is the current default.
- **Savestates are dev/testing only.** Never part of hunt execution. Execution must work from the player's current in-game state.

## Open Problems
None.

## Recent Changes (Milestone 5 Prep — 2026-03-13)
- **`_derive_dev_restart_from_config`** now always returns all three Lua workers regardless of method kind. Both workers coexist on ports 8765/8766 with no conflicts; loading all of them eliminates "wrong script loaded" errors.
- **`_restart_mgba(config)`** helper added after `_build_dev_restart_command`. Windows-only (no-op elsewhere). Calls `_build_dev_restart_command` with `verify_ready=True`, blocks until both TCP workers are reachable.
- **`shinydex run`** gains `--no-restart` flag. Default behavior calls `_restart_mgba` before `Orchestrator.run()`.
- **`shinydex plan --run`** gains `--no-restart` flag. Calls `_restart_mgba(merged)` after config merge and before `Orchestrator.run()`.
- **`tests/test_cli.py`**: `test_dev_restart_derives_scripts_and_port_from_config` updated to expect all three scripts in the comma-separated `-LuaScriptPath` value.
- 123 tests passing (unchanged count).

## Recent Changes (Milestone 4)
- **DB renamed** `runs.db` → `shinydex_agent.db` across config default, CLI defaults, presets, `agent.yaml`.
- **`ShinydexEntry` dataclass** added to `storage/models.py`.
- **`shinydex` table** added to `shinydex_agent.db`: DDL + `seed_shinydex` (INSERT OR IGNORE + UPDATE uncaught), `mark_caught`, `get_next_target` (priority ASC, encounter_rate DESC), `list_dex`, `get_dex_stats`.
- **`config/merge.py`**: `merge_config_override` — dump → deep-merge → re-validate. `extra="forbid"` means invalid override keys raise `ValidationError` immediately.
- **Orchestrator caught hook**: fires after `store_run`; `attempt.get("caught", True)` handles soft_reset_starter (no `caught` key) correctly.
- **Seed catalog**: `data/obtainable/pokemon_firered_us.yaml` — 16 entries. Soft resets carry `target_label` override; random encounters carry named `location` string for future planner use.
- **`location` field** added to `ShinydexEntry`, DB schema, seed YAML, and CLI loader. `home_tile` x/y is map-local so location is a named identifier (`route_1`, `mt_moon_1f`), not coordinates. A future location registry will resolve names to walk config.
- **CLI commands**: `init-dex` (seed DB), `dex-status` (caught/total + next target), `plan` (print recommendation), `plan --run` (merge config + fire orchestrator directly).
- **`plan --run`** is the primary autonomous loop entry point: pick next target → merge preset + override → run → orchestrator marks caught → repeat.
- 123 tests passing.

## Next Step
Merge `worktrees/claude` into master. After merge, next milestone candidates:
- Location registry: resolve `location` names to `route_actions` + `home_tile` config, enabling `plan --run` to navigate to the hunt spot without manual player positioning.
- LLM-driven overworld navigation to reach hunt locations (Milestone 5).
- Codex queue: CT-8 (env.json artifact), CT-9 (list filters), CT-10 (attempt-timing stats).

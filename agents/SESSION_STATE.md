# SESSION_STATE

## Project
Local automation runner for emulator-driven Pokemon shiny hunting (Gen 3 / mGBA-first). Python orchestrates run lifecycle, artifacts, and storage. Lua workers own all emulator input sequences and per-attempt timing. The two layers communicate over TCP sockets.

## Current Goal
RNG seed architecture cleaned up and corrected (2026-03-15). Hour-hand sweep removed, jitter double-random fixed, post-seed jitter removed. `jitter_frames_max: 511` in preset. 123 tests passing.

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

## Recent Changes (RNG Cleanup — 2026-03-15)
- **Hour-hand sweep removed**: `hour_hand_max_frames` field dropped from `SoftResetStarterConfig`, `_hour_hand_frames()` deleted from `soft_reset_starter_lua.py`, `hourHandFrames` parameter removed from `expandActions` and `appendFireRedMenuSequence`. Root cause for abandonment: TM0 stride coincidence (7 × 18,752 mod 65,536 ≈ 0) collapsed any stride-based deterministic sweep to period ~399 attempts.
- **Post-seed jitter removed**: three `jitter()` calls after the title A-press deleted from `appendFireRedMenuSequence` in `firered_utils.lua`. Gen 3 RNG does not advance on idle frames; those waits were pure overhead (~1.5s average per attempt wasted).
- **Double-random jitter fixed**: previously Python picked J ∈ [0, max] and Lua did `math.random(0, J)`, concentrating actual waits near 0 (E[W] = max/4). Now the Python-passed value is used directly as the wait. `math.randomseed` block in the worker removed (now dead code). Logged `jitter_frames` now reflects actual wait applied.
- **`jitter_frames_max` raised to 511 in preset**: covers 512 of the 1,024 reachable TM0 seeds (orbit period = 65,536 / GCD(18,752, 65,536) = 1,024) × 57 minute-hand positions = 29,184 PID positions, ~97% probability of containing a shiny.
- **README updated**: new `## RNG seed diversity` section documents the orbit math, the jitter/minute-hand tradeoff table, and the "≥1 shiny in space" probability per `jitter_frames_max` setting.
- **Duplicate-PID analysis**: observed 8/131 duplicates (effective pool ~1,073) confirmed the double-random was the culprit — all duplicate pairs were separated by exactly 57 or 114 attempts (minute-hand cycle boundary), with jitter providing only ~19 effective seeds instead of 61.
- 123 tests passing.

## Recent Changes (2D PID Sweep — 2026-03-14)
- **Root cause identified**: Gen 3 LCG is event-driven — `gRngValue` only advances via explicit `Random()` calls. Idle overworld waiting produces zero advances. The observed period-7 duplicate PIDs were caused by TM0 hardware timer wrap combined with the lack of any overworld RNG advancement.
- **State_path fix**: `soft_reset_starter_lua.py` now sends the resolved state path only on attempt 1. Loading the savestate every attempt restored hardware timer registers to the same value, causing identical RNG seeds across all attempts.
- **Minute-hand sweep**: N Left→Up player turn pairs injected into `soft_reset_starter_worker.lua` after the B-press (dismiss journal) and before party selection. Each direction change fires the turn-encounter `Random()` call regardless of tile type — exactly 2 LCG advances per pair. 0–56 pairs = 57 distinct gRngValue offsets.
- **Timing**: 180-frame pre-wait after B-press (overworld must be interactive); 4-frame inter-tap gap empirically confirmed as minimum (below 4, FireRed chains inputs into a walk). Worst-case overhead at N=56: 852 frames ≈ 14s.
- **Duplicate-PID tracking**: `status.py` computes `distinct_pid_count`, `duplicate_pid_count`, `duplicate_pid_rate` from live timeline; `cli.py` prints them in `shinydex status`.
- **Config fields**: `minute_hand_max_frames` added to `SoftResetStarterConfig`. Default 0 (disabled).
- **Validation**: 30 runs, 0 duplicate PIDs confirmed at `minute_hand_max_frames: 56`, `jitter_frames_max: 0`.
- **Merge**: `worktrees/claude` merged into `master` (2026-03-14). Stray partial changes on master discarded; worktree code wins all conflicts.

## Next Step
Next milestone candidates:
- Validate jitter fix: run 200+ attempts with `jitter_frames_max: 511` and confirm duplicate rate drops to birthday-paradox baseline (~0.3% expected collisions at 29,184 pool).
- Reduce 180-frame pre-wait overhead (test at 90f or 60f; must confirm overworld is interactive before turn inputs fire).
- Disable `debug_logging` and reset `attempt_limit` in preset for production hunts.
- Location registry: resolve `location` names to `route_actions` + `home_tile` config, enabling `plan --run` to navigate to the hunt spot without manual player positioning.
- LLM-driven overworld navigation to reach hunt locations (Milestone 5).
- Codex queue: CT-8 (env.json artifact), CT-9 (list filters), CT-10 (attempt-timing stats).

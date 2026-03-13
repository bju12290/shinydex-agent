# SESSION_STATE

## Project
Local automation runner for emulator-driven Pokemon shiny hunting (Gen 3 / mGBA-first). Python orchestrates run lifecycle, artifacts, and storage. Lua workers own all emulator input sequences and per-attempt timing. The two layers communicate over TCP sockets.

## Current Goal
Milestone 3 follow-up complete. Soft reset error recovery, catch sequence robustness, and fallback ball support all implemented and working.

## Current Architecture

- `scripts/mgba/random_encounter_worker.lua` — flee-and-continue loop + full catch stage machine. `walk_until` holds B + alternates two directions until `firered_in_wild_battle` fires. `home_zone_check`/`home_zone_correct` for drift correction. Catch stages: `catch_text_wait → catch_text_buffer → catch_text_dismiss → catch_menu_wait → catch_menu_buffer → catch_nav_to_bag → catch_nav_to_bag_gap → catch_open_bag → catch_bag_open_wait → [catch_pocket_nav →] catch_slot_normalize → [catch_slot_nav →] catch_select_ball → catch_confirm_buffer → catch_confirm_yes → catch_throw_wait → catch_throw_buffer → catch_throw_dismiss → catch_post_dismiss_wait → catch_overworld_settle` (or `catch_dismiss_caught_flow` / `catch_broke_free → catch_retry_menu_buffer → catch_open_bag`). `CATCH_ALL_ENCOUNTERS` test flag at top of file (must be `false` before merge).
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
- **Soft reset error recovery**: `prepare` stage now always does `emu:reset()` + FireRed menu sequence instead of `loadStateFile`. `statePath` is no longer used for recovery.
- **Catch sequence robustness fixes**:
  - Added `catch_slot_normalize` stage (Down × 17 → Cancel) before every `catch_slot_nav`. Fixes bag cursor saved in gSaveBlock1 after a catch not being at Cancel on next battle open.
  - `catch_dismiss_caught_flow` now also checks `firered_battle_action_ready` → `catch_broke_free`. Fixes hang when wild Pokémon attacks after a broke-free (code was waiting for overworld that never came).
  - No-balls fallback: instead of immediately completing (causing mid-battle loadstate), falls back to flee when `findPreferredBall` returns nil and flee is configured.
- **Fallback ball support**: `catch_broke_free` now keeps `upPresses` from `findPreferredBall` and sets `catchSlotNavOffset = upPresses` so the slot is correctly navigated even when a ball type runs out and a fallback type shifts the slot list.
- **Post-catch save + soft reset removed**: soft reset after catch does not fix the bag cursor (cursor position is saved in gSaveBlock1 and restored on reload). Cursor normalization (`catch_slot_normalize`) solves the problem instead. `post_catch_save_*` and `post_catch_soft_reset` stages removed. `CatchConfig.post_catch_save_timeout_frames` removed from Python config.

## Next Step — Milestone 4: Shinydex Tracking + Rule-Based Planner

### Goal
Persist the obtainable shiny catalog per game and track caught status. Layer a rule-based planner on top that selects the next hunt target and its config.

### Storage
- New `shinydex` table in the existing `runs.db` (same SQLite file, additive migration via `_ensure_column`).
- Seed data lives in versioned YAML files: `data/obtainable/<game_id>.yaml` (e.g. `pokemon_firered_us.yaml`). Defines the full catalog for that ROM — not generated, hand-authored.
- A new CLI command (`shinydex init-dex --config agent.yaml`) seeds the DB from the seed YAML for the configured `game_id`. Idempotent (upsert by `game_id` + `species_id`).

### `shinydex` Table Schema
| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `game_id` | TEXT | e.g. `pokemon_firered_us` |
| `species_id` | INTEGER | National dex number — stable key |
| `pokemon_name` | TEXT | Display name, e.g. `beldum` |
| `hunting_method` | TEXT | `soft_reset_starter` or `random_encounter` |
| `encounter_rate` | REAL | For planner ranking (higher = more common = lower priority) |
| `priority` | INTEGER | User-overridable sort key; lower = hunted first |
| `preset_name` | TEXT | Base preset path, e.g. `gen3/firered_random_encounter` |
| `config_override` | TEXT | Nullable JSON blob; species-specific overrides merged on top of preset at run time |
| `caught` | INTEGER | Bool (0/1) |
| `caught_run_id` | TEXT | FK to `runs` table, nullable |
| `caught_at` | TEXT | ISO timestamp, nullable |

### Config Merge at Run Time
1. Load base preset from `presets/<preset_name>.yaml` → `AgentConfig`
2. If `config_override` is non-null: deep-merge the JSON blob on top
3. Hand the merged config to the runner

Merge utility lives in `config/load.py` (or a new `config/merge.py`). Follows the existing config-first pattern.

### Planner Query
`shinydex plan --config agent.yaml` selects:
```sql
SELECT * FROM shinydex
WHERE game_id = ? AND caught = 0
ORDER BY priority ASC, encounter_rate DESC
LIMIT 1
```
Prints the recommended species + the preset + any override, and the resolved `shinydex run` invocation.

### CLI Commands
- `shinydex init-dex` — seed DB from `data/obtainable/<game_id>.yaml`
- `shinydex dex-status` — caught vs obtainable count, last caught, next target (Milestone 4 deliverable from CONTEXT.md)
- `shinydex plan` — print next recommended target + config

### Caught Signal
When a run completes with `shiny_caught=true`, the orchestrator looks up the species in `shinydex` by `game_id` + `species_id` and updates `caught=1`, `caught_run_id`, `caught_at`. This is the hook from Milestone 3 (catch sequence) into Milestone 4.

### Files to Touch
- `src/shinydex_agent/storage/db.py` — new `shinydex` table DDL, migration, CRUD helpers (`seed_shinydex`, `mark_caught`, `get_next_target`, `list_dex`)
- `src/shinydex_agent/storage/models.py` — new `ShinydexEntry` dataclass
- `src/shinydex_agent/config/load.py` (or `config/merge.py`) — `merge_config_override(base: AgentConfig, override_json: str) -> AgentConfig`
- `src/shinydex_agent/core/orchestrator.py` — call `mark_caught` after a `shiny_caught` result
- `src/shinydex_agent/cli.py` — `init-dex`, `dex-status`, `plan` commands
- `data/obtainable/pokemon_firered_us.yaml` — seed catalog (new file)
- `tests/test_shinydex.py` — storage, merge, planner query tests

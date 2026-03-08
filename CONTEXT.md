# Project Context

> **AGENT INSTRUCTIONS:**
> - Keep entries short and factual — this is a handoff document
> - When starting a new worktree, copy the latest status into "In progress"
> - When finishing a worktree, move completed work to "Just finished" and delete stale worktree entry
> - Never delete previous entries, just add new ones above the most recent entry

---

## Claude Next

Ordered by dependency. Each item unblocks the next.

### 1. Shiny catch sequence *(Milestone 3 completion)*
When a shiny is detected, the runner currently stops and reports — it does not catch.
Add an optional `catch_on_shiny: true` config flag that drives a ball-throw sequence
in Lua after the shiny flag fires. Ball selection (first usable ball in bag) and
catch confirmation belong in Lua; Python just checks the post-catch party snapshot.
This makes the loop self-completing: find shiny → catch → save → report.
**Prerequisite:** flee loop (so we understand the battle action menu navigation already).

### 2. Party/inventory maintenance *(Milestone 3 completion)*
For long RE runs, the player's Pokemon will take chip damage from turns where flee fails.
Add a `heal_strategy: pokemon_center` path: after a flee attempt exhausts `max_flee_attempts`
and falls back to a loadstate, or when HP drops below `heal_hp_threshold`, navigate to the
nearest Pokecenter before resuming grass walking. This is Lua-owned navigation (walk to
center, interact, heal, walk back). Config drives the center coordinates/route.
**Prerequisite:** flee loop (defines when heal triggers).

### 3. Shinydex tracking *(Milestone 4 start)*
Persist which shinies have been caught to a `shinydex.db` or table in `runs.db`.
Track the obtainable shiny set per `game_id` (hardcoded list per ROM version — not AI).
Add `shinydex status` CLI command: shows caught vs obtainable count, last caught, next target.
This is the data foundation for the planner.
**Prerequisite:** catch sequence (need a reliable "caught" signal to record).

### 4. Rule-based planner *(Milestone 4 — accessible-pool scope only)*
After a shiny is caught, the planner selects the next target from the pool the user can
already reach on their save file. Rule-based: rank uncaught obtainable shinies by encounter
rate, rarity, or user-defined priority. Write a `shinydex plan` CLI command that prints the
recommended next target and the preset to use. LLM is optional and additive later.
**Scope boundary:** assumes user supplies a save where targets are already accessible.
The planner does NOT unlock new areas or progress the story — that is step 6+.
**Prerequisite:** shinydex tracking (needs the caught/obtainable data to reason over).

### 5+. Game progression agent *(Milestone 5 — major scope expansion)*
To hunt from a fresh save or reach late-game targets, the agent needs to actually play the
game. This is a fundamentally different problem from hunting and represents roughly as much
work as steps 1–5 combined.

**What it requires:**

- **Battle controls**: expose move selection, Pokemon switching, and item use in-battle as
  Lua-callable primitives (currently only flee and catch are planned)
- **Overworld navigation**: walk to arbitrary map coordinates or named locations; interact
  with NPCs; handle doors, transitions, and scripted events
- **Battle strategy**: choose moves, manage PP, handle type matchups, switch when outmatched.
  Rule-based logic can cover early-game; Gym Leaders likely need LLM judgment due to their
  variety and the situational nature of move selection
- **Story/progress tracking**: know which badges, key items, and script flags are set so the
  planner knows what areas and targets are currently accessible
- **Resource management**: money, ball supply, healing items — buy and restock as needed

**LLM role here**: the LLM is not optional at this layer. Move selection against Gym Leaders
requires game knowledge and situational judgment that rule-based logic cannot generalize well.
The LLM would receive a structured battle state (active Pokemon, moves + PP, enemy species/
moves if known, items available) and return an action. All irreversible actions (save, release,
overwrite) remain gated behind explicit confirmation policy.

**Prerequisite:** steps 1–5 complete; battle/navigation control primitives designed first
before any LLM wiring, so the tool surface is stable before the agent layer is added.

---

## 2026-03-08 (shared Lua helper + soft reset fallback)

**Status:** Soft reset fallback fully working in `worktrees/claude`. Flee loop + soft reset verified end-to-end: 3/3 attempts succeeded, 0 failures, 0 recoveries.

**Just finished:**
- `scripts/mgba/firered_utils.lua` (new): shared helper module loaded via `dofile` by both workers.
  - `appendAction`, `appendTapUntilAction`, `appendFireRedMenuSequence` — single source of truth for the FireRed reset navigation sequence.
- `scripts/mgba/soft_reset_starter_worker.lua`: removed 3 duplicated local action-builder functions; loads `firered_utils.lua` via `debug.getinfo` path resolution; aliases shared functions locally.
- `scripts/mgba/random_encounter_worker.lua`:
  - Loads `firered_utils.lua` via `dofile`.
  - Added `worker.recoveryMode = false` field.
  - `flee_soft_reset` stage: replaces 6 custom reset stages with 7 lines — `emu:reset()`, populate recovery queue via `FireredUtils.appendFireRedMenuSequence` + 180-frame stability wait, set `recoveryMode = true`, go to `next_action`.
  - `startNextAction` nil branch: if `recoveryMode`, sets `canSkipLoadstate = true` and calls `completeWorker(fleeEncountered)` instead of reading enemy party.
  - Zero-data guard: if `readEncounterPokemon` returns `level=0 / species=0 / maxHp=0`, calls `failWorker` instead of propagating a ghost result.
  - Stability wait (180 frames): added after `appendFireRedMenuSequence` in `flee_soft_reset` to absorb transient callback2 state during Continue loading, preventing `firered_in_wild_battle` from firing prematurely on the next attempt.
- `firered_utils.lua` also copied to main repo `scripts/mgba/` to keep it consistent with the updated `soft_reset_starter_worker.lua` there.

**Verified flow:** encounter → (flee fails, no inputs) → soft reset → menu nav → 180f wait → overworld → completeWorker → skip savestate → walk → encounter → repeat. 3/3 attempts, 0 failures.

**Known timing debt (next steps):**
- All flee stage waits are hardcoded frames (not checkpoint-based). The correct fix is to discover the `firered_battle_action_ready` callback2 address via `debug_logging: true` during a live battle and replace each fixed wait with a proper `wait_until` checkpoint. This applies to: `flee_text_wait` (300f), `flee_menu_wait` (180f), `flee_result_wait` (60f), `flee_overworld_wait` (300f), `flee_retry_wait` (120f).

**Pending:**
- Commit `worktrees/claude` changes.
- Replace hardcoded flee timing with memory-pointer checkpoints (see timing debt above).

---

## 2026-03-07 (flee loop)

**Status:** Flee-and-continue loop implemented and verified working in `worktrees/claude`.

**Just finished:**
- `config/models.py`: Added `max_flee_attempts: int = Field(default=5, ge=0)` to `RandomEncounterConfig`.
- `methods/random_encounter_lua.py`: Passes `max_flee_attempts` and `flee_hp_threshold` in ATTEMPT request.
- `scripts/mgba/random_encounter_worker.lua`:
  - Added `persistentState` (module-level, survives across attempts): `canSkipLoadstate` flag.
  - `prepare` stage: checks `canSkipLoadstate`; skips `loadStateFile` after a successful flee.
  - `startNextAction` (when route_actions complete): non-shiny + HP above threshold → flee sequence instead of `completeWorker`.
  - Added `readPlayerHp` helper (reads player HP/maxHP from WRAM for HP-threshold check).
  - Flee stage machine:
    - `flee_text_wait` (300 frames / 5s): waits for "A wild X appeared!" to render.
    - `flee_text_dismiss` (A press): dismisses the dialog.
    - `flee_menu_wait` (180 frames / 3s): waits for battle action menu to appear.
    - `flee_nav_down` / `flee_nav_right` (8 frames each): navigates cursor to RUN (bottom-right of 2×2 menu).
    - `flee_a_press` (8 frames A): selects RUN.
    - `flee_result_wait` (60 frames): waits for "Got away safely!" or "Can't escape!".
    - `flee_result_dismiss` (A press): dismisses result message.
    - `flee_overworld_wait` (300 frames): polls `firered_overworld_ready`; detects faint via HP=0.
    - `flee_retry_wait` (120 frames): covers enemy turn after failed flee; then retries via `flee_a_press`.
  - On successful flee: sets `persistentState.canSkipLoadstate = true`; result sent to Python.
  - On faint or max retries exceeded: `canSkipLoadstate` stays false; next attempt reloads savestate.
- `presets/gen3/firered_random_encounter.yaml`: Added `max_flee_attempts: 5`; updated comments.
- `agent.yaml`: Added `max_flee_attempts: 5`.
- Tests: 4 new tests for `max_flee_attempts` config field. 76 passing.
- Verified: 3/3 attempts succeeded, 3 distinct PIDs (real RNG variance confirmed).

**Known timing debt:**
- All flee waits are hardcoded frames (not checkpoint-based). Future: discover `firered_battle_action_ready`
  callback2 address via `debug_logging: true` and add as a proper `wait_until` checkpoint.

**Pending:**
- Commit `worktrees/claude` changes.

---

## 2026-03-07 (continued)

**Status:** `random_encounter` method fully functional end-to-end in `worktrees/claude`.

**Just finished:**
- Fixed `gEnemyParty` address in `random_encounter_worker.lua`:
  - Wrong: `0x02024404` (was reading mid-player-party)
  - Correct: `0x0202402C` (verified via live mGBA memory probe during a battle)
  - Layout: `gEnemyParty` (6×100 bytes) immediately precedes `gPlayerParty` (`0x02024284`)
- Verified via 3-attempt live run: Species 19 (Rattata), Level 2, valid PID/shiny_value decode
- 72 tests passing

**Pending:**
- Commit `worktrees/claude` changes (cli.py, PS1, Lua worker address fix, agent.yaml, AGENTS.md)
- CT-7 through CT-10 remain in Codex queue

---

## Design: Replace hard savestate reload with flee-and-continue loop

**Why:** Current random_encounter reloads the savestate between every attempt. This resets
the RNG seed identically each time → same Pokemon every attempt. Running away instead of
reloading keeps the RNG advancing naturally, giving genuine randomness across attempts.
It also avoids the mGBA loadstate overhead and produces a more realistic play pattern.

**Proposed attempt loop (Lua-owned):**

```
loop:
  walk_until firered_in_wild_battle           # walk in grass until encounter
  read enemy Pokemon (check shiny)
  if shiny → report shiny, stop
  flee_until firered_overworld_ready          # run away; retry if flee fails
  if flee failed (fainted) → soft reset, restart loop
  continue loop (walk again)
```

**Key behaviors:**

1. **Flee attempt**: On the battle turn, navigate to Run (Fight→Run or Bag→Run depending
   on menu position). Press A. If flee succeeds, `firered_overworld_ready` fires → continue.
2. **Failed flee**: Some Pokemon have high Speed and block escape. Detect by checking
   whether the battle is still active after the turn resolves. If so, try to run again
   on the next available turn. Bounded retry (e.g., 5 flee attempts before giving up).
3. **Faint fallback**: If the player's Pokemon faints (HP = 0, or overworld callback
   never returns and a "whited out" screen is detected), do a soft reset to the
   pre-grass save and restart the walk loop. This recovers any edge-case bad state.
4. **No `heal_strategy` needed** for most hunts since the enemy is always level ~2–5 and
   the player's Pokemon easily survives. If HP drops below threshold (configurable),
   fall back to loadstate reload as a safety net.

**Checkpoints needed (new or verify existing):**
- `firered_overworld_ready` — already exists, fires when overworld callback is active
- `firered_in_wild_battle` — already exists
- `firered_fainted` — new: detects whiteout/faint screen (likely a specific callback or
  task function pointer; discover via `debug_logging: true` during a forced faint)
- Or simpler: check `gPlayerParty[party_slot].hp == 0` directly in Lua

**Config changes needed:**
- `max_flee_attempts` (default 5) — per-encounter flee retry limit before loadstate fallback
- `flee_hp_threshold` — if player HP below this fraction, use loadstate instead of flee
  (keeps the current `heal_hp_threshold` field or repurposes it)

**Files to touch:**
- `scripts/mgba/random_encounter_worker.lua` — replace post-result loadstate with flee loop;
  add `flee_until` action stage or inline flee logic
- `src/shinydex_agent/config/models.py` — add `max_flee_attempts`, keep `heal_hp_threshold`
- `presets/gen3/firered_random_encounter.yaml` — update route_actions / add flee config
- `tests/test_random_encounter_runner.py` — add flee-path and faint-fallback test cases

---

## Queued Tasks (Codex — Junior Dev delegation)
> Delegated to Codex. I own design and review; Codex owns execution.
> Each task includes files to touch and a verify step. Run `pytest` after every task.

### CT-6: `shinydex compare <run_id_a> <run_id_b>` command *(medium)*
**Why:** Listed in design.md as a planned command; infra already exists.
**Files:**
- `src/shinydex_agent/cli.py` — add `compare` command with two positional `run_id` args,
  `--workspace` option (default `runs`), and `--json` flag
- `src/shinydex_agent/core/reporting.py` — add `render_compare_report(summary_a, summary_b) -> str`
  that shows side-by-side deltas for: `status`, `attempts_total`, `attempts_succeeded_total`,
  `failed_attempts_total`, `attempt_failure_rate`, `attempt_rate_per_min`, `runtime_seconds`,
  `shiny_found`, `distinct_pid_count`, `duplicate_pid_count`
- `tests/test_cli.py` — test: two run directories each with a `summary.json`; call
  `shinydex compare <id_a> <id_b>`; verify exit 0 and output contains both run IDs
- `tests/test_reporting.py` — unit test for `render_compare_report`

**Pattern:** `report` command reads one `summary.json`; `compare` reads two and diffs them.
The command prints the rendered comparison to stdout (no file written).
`--json` outputs `{"run_a": <summary_a>, "run_b": <summary_b>, "delta": {...}}`.

---

### CT-7: `shinydex init --preset <name>` flag *(medium)*
**Why:** Makes `shinydex init` useful beyond the blank default config.
**Files:**
- `src/shinydex_agent/cli.py` — add `--preset` option to `init`; if provided, look up
  `REPO_ROOT / "presets" / "gen3" / f"{preset}.yaml"` and copy it to `output` unchanged
  (preserving comments). If preset name not found, print available presets and exit 1.
- Add `--list-presets` flag that prints all YAML filenames in `presets/gen3/` (stems only)
  and exits 0.
- `tests/test_cli.py` — tests: `init --preset firered_soft_reset` writes a file containing
  `game_id: pokemon_firered_us`; `init --list-presets` prints `firered_soft_reset`;
  `init --preset nonexistent` exits 1.

---

### CT-8: Write `env.json` artifact at run start *(medium)*
**Why:** Design doc specifies `runs/<run_id>/env.json`; it's currently never written.
**Files:**
- `src/shinydex_agent/core/run_context.py` — add `env_path: Path` field;
  set to `run_dir / "env.json"` in `RunContext.create()`
- `src/shinydex_agent/core/orchestrator.py` — after `write_yaml(config_snapshot_path, ...)`
  write `env.json` via `write_json(run_context.env_path, {...})`. Contents:
  `platform` (from `platform.system()`), `python_version` (from `platform.python_version()`),
  `shinydex_agent_version` (hardcode `"dev"` for now), `started_at` (ISO string)
- `tests/test_orchestrator.py` — assert `(run_context.run_dir / "env.json").exists()`
  and that it contains `"platform"` key after `Orchestrator.run()`

---

### CT-9: `shinydex list` filters: `--status` and `--shiny-only` *(medium)*
**Why:** With many runs in the DB, filtering is essential UX.
**Files:**
- `src/shinydex_agent/storage/db.py` — add optional `status: str | None = None` and
  `shiny_only: bool = False` params to `list_runs()`; build the `WHERE` clause from them
- `src/shinydex_agent/cli.py` — add `--status TEXT` and `--shiny-only` options to `list`;
  pass them through to `list_runs()`
- `tests/test_storage.py` — tests: store 3 runs with different statuses, filter by
  `status="completed"` returns only matching runs; `shiny_only=True` returns only
  runs with `shiny_found=True`
- `tests/test_cli.py` — test: invoke `list --status completed --json`, verify only
  matching runs appear

---

### CT-10: Add attempt-timing stats to `shinydex stats` *(medium)*
**Why:** `get_stats()` already queries the attempts table for jitter; adding duration is trivial SQL.
**Files:**
- `src/shinydex_agent/storage/db.py` — add `avg_attempt_duration_seconds` (`AVG(duration_seconds)`)
  and `total_runtime_seconds` (`SUM(duration_seconds)`) to the `attempt_row` query in `get_stats()`;
  include them in the returned dict (round to 3 decimal places, return `None` if no attempts)
- `src/shinydex_agent/cli.py` — display the two new fields in `stats` command output
- `tests/test_storage.py` — assert `get_stats()` returns correct `avg_attempt_duration_seconds`
  and `total_runtime_seconds` values after `store_attempts()`

---

## Open Issues (carry forward until resolved)
- worktrees/claude venv not set up with uv (user noted); tests run against main repo venv

## 2026-03-07

**Status:** `dev-restart --config` fully working in `worktrees/claude`. Verified end-to-end.

**Just finished:**
- Fixed `shinydex dev-restart --config agent.yaml` so agents can start the full stack autonomously.
- Root cause was a PS1 `-File` mode array-param bug: multiple Lua script paths passed as
  space-separated tokens caused the second path to land in `$RomPath`, making mGBA try to load a
  Lua script as a ROM. Fix: CLI joins paths with commas; PS1 splits on commas before use.
- Renamed ROM to `pokemon_firered_us.gba` (spaces in path caused `Start-Process -ArgumentList`
  failures in PS5.1).
- Updated `Start-MgbaAndAttach` to use `Start-Process -PassThru` (eliminates PID-tracking loop).
- Updated AGENTS.md + MEMORY.md with correct invocation pattern and constraints.
- Verified: `shinydex dev-restart --config agent.yaml` → ROM loads, both Lua scripts loaded,
  HTTP + RE worker endpoints reachable (port 8766). 72 tests passing.

**Pending:**
- Commit worktrees/claude changes (cli.py `--config` fix, PS1 ROM rename + array fix, AGENTS.md)
- Verify `gEnemyParty` address for `pokemon_firered_us` in `random_encounter_worker.lua` (marked TODO)
- CT-7 through CT-10 remain in the Codex queue

## 2026-03-06

**Status:** Milestone 3 infrastructure + `random_encounter` method in `worktrees/claude`.

**Just finished:**
- `config/models.py`: Added `RandomEncounterConfig`; `AgentConfig.method` is now a Pydantic v2
  discriminated union (`SoftResetStarterConfig | RandomEncounterConfig`).
  Added `random_encounter_lua_worker_port` (default 8766) to `EmulatorConfig`.
  Added `walk_until` action kind: holds B + alternates two direction buttons until checkpoint fires.
- `methods/base.py`: Added `result_snapshot()` and `close()` as abstract methods.
- `core/orchestrator.py`: Replaced hard-coded soft_reset_starter check with inline
  if/elif dispatch (preserves test patchability). Runner type annotation updated to `MethodRunner`.
- `methods/random_encounter.py`: New `RandomEncounterRunner` — full loop, recovery, health
  check, sentinel stop, shiny detection, party maintenance stub.
- `methods/random_encounter_lua.py`: New `RandomEncounterLuaClient` — TCP socket client on
  port 8766, same protocol as SoftResetStarterLuaClient but encodes `route_actions`.
- `scripts/mgba/random_encounter_worker.lua`: New Lua worker on port 8766. Full action
  executor (wait/wait_until/tap_until/walk_until/press). `walk_until` holds B | dir every frame,
  alternates direction on tap_interval_frames. Reads encounter Pokemon from `ENEMY_PROFILES`
  (addresses marked TODO; verify via debug_logging). `firered_in_wild_battle` checkpoint.
- `config/load.py`: Resolves relative `state_path` fields against config file directory (not CWD).
- `presets/gen3/firered_random_encounter.yaml`: Preset using `walk_until` for FireRed encounter hunting.
- Tests: new tests for walk_until validation, config, orchestrator dispatch, and runner.
- Verification: `64 passed` (main repo venv against worktrees/claude/tests/).

**Active worktrees:**
- `worktrees/claude` (current work; pending merge)

---

## 2026-03-06

**Status:** Completed dev-restart automation update in `worktrees/dev-restart-adjustments`.

**Just finished:**
- Updated `scripts/dev/restart-mgba-dev.ps1` so `shinydex dev-restart` no longer stops at manual Lua loading:
  - resolves shared emulator assets from the main checkout when run from a sparse worktree
  - auto-generates and loads `scripts/dev/_mgba_bootstrap.lua`
  - auto-loads configured Lua scripts into mGBA
  - waits for both `mGBA-http` and the Lua worker socket by default before returning
- Added `shinydex dev-restart` CLI overrides: `--rom-path`, `--state-path`, `--lua-script` (repeatable),
  `--base-url`, `--lua-worker-host`, `--lua-worker-port`, `--ready-timeout-seconds`, `--verify-ready/--no-verify-ready`
- Added CLI tests covering the default and override invocation paths.
- Updated `README.md` and `AGENTS.md` to reflect automated bootstrap flow.

**Verification:** `11 passed` (test_cli.py). Live stack: FireRed loaded, bootstrap ran, probe returned ok.

---

## 2026-03-06

**Status:** Completed CT-6 in `worktrees/shinydex-init-preset`.

**Just finished:**
- Added `shinydex compare <run_id_a> <run_id_b>` in `src/shinydex_agent/cli.py` with:
  - two positional run IDs, `--workspace` option, `--json` flag
  - `{"run_a": ..., "run_b": ..., "delta": ...}` JSON output
- Added `render_compare_report(summary_a, summary_b)` in `src/shinydex_agent/core/reporting.py`.
- Tests: `test_compare_renders_two_run_ids`, `test_render_compare_report_includes_delta_table`.

## 2026-03-06

**Status:** CT-5 completed in `preset-validation-test`.

**Just finished:**
- Added preset validation test in `tests/test_config.py`:
  - loads `REPO_ROOT / "presets/gen3/firered_soft_reset.yaml"`
  - asserts `project.game_id == "pokemon_firered_us"`
  - asserts `method.kind == "soft_reset_starter"`
  - asserts `policy.runtime_limit_hours == 12.0`
- Added `REPO_ROOT = Path(__file__).resolve().parents[1]` in test module for preset path resolution.
- Verification: `..\.venv\Scripts\python.exe -m pytest tests\test_config.py -q` -> `16 passed`.

---

## 2026-03-06

**Status:** Completed CT-4 in `worktrees/orchestrator`.

**Just finished:**
- Added `_SentinelStoppedRunner` to `tests/test_orchestrator.py`.
- Added `test_run_records_stopped_status_on_sentinel_stop` using `_SentinelStoppedRunner`.
- Test asserts both:
  - `summary["status"] == "stopped"`
  - persisted run record status in DB is `"stopped"`.
- Verification:
  - `.venv\Scripts\python.exe -m pytest tests\test_orchestrator.py --ignore-glob=pytest-cache-files-*`
  - Result: `3 passed`.
  - `.venv\Scripts\python.exe -m pytest --ignore-glob=pytest-cache-files-*`
  - Result: `53 passed`.

---

## 2026-03-06

**Status:** Completed CT-1, CT-2, and CT-3 in `worktrees/orchestrator`.

**Just finished:**
- CT-1: Updated `agent.yaml` storage DB path from `runs\runs.db` to `runs/runs.db`.
- CT-2: Exported `StuckDetector` from `src/shinydex_agent/detectors/__init__.py`.
- CT-3: Updated `AGENTS.md` Important commands list to include `shinydex report` and `shinydex stop`.
- Verification:
  - `python -c "from shinydex_agent.detectors import StuckDetector"` exits 0.
  - `pytest` run attempted after each task; currently blocked by environment permission issues (`WinError 5` on temp/cache paths), plus pre-existing unrelated failures in this worktree.

---

## 2026-03-05

**Status:** Milestone 2/3 gap work in `worktrees/claude`.

**Just finished:**
- Added `shinydex report <run_id>` CLI command — re-renders `report.md` from `summary.json`
- Added `shinydex stop` CLI command — writes `runs/STOP` sentinel for graceful stop
- Added sentinel polling to runner (`_should_stop`) with auto-delete on detection
- Added `stop_requested` to runner `result_snapshot()` and orchestrator status logic
- Extracted `StuckDetector` class to `src/shinydex_agent/detectors/stuck.py`
  - Stateful: tracks frame stall, attempt progress stall, emulator disconnect
  - `mark_progress(now=None)` resets the progress clock
  - Runner now delegates health check logic to `StuckDetector`
- Created `presets/gen3/firered_soft_reset.yaml`
- Fixed pre-existing test bug: `test_status_falls_back_to_latest_stored_run` missing 3 `RunRecord` fields
- Suite: `43 passed, 1 subtests passed`

**Active worktrees:**
- `worktrees/claude` (current work; pending merge)

---

## 2026-03-05

**Status:** `high-level-error-handling` merged into `master`; high-level wedge/disconnect handling + Lua worker stability hardening are now in main repo.

**Just finished:**
- Added high-level run-health handling in Python runner:
  - `progress_stall_timeout_seconds`
  - `high_level_recovery_limit`
  - metrics/reporting/storage wiring for:
    - `high_level_recoveries_total`
    - `progress_stalls_total`
    - `emulator_disconnects_total`
- Added high-level diagnostic artifacts on failure/recovery:
  - `runs/<run_id>/memory/high_level_failure_*.json`
  - optional `runs/<run_id>/frames/high_level_failure_*.png`
- Hardened Lua worker socket lifecycle in:
  - `scripts/mgba/soft_reset_starter_worker.lua`
  - protected error raising from global pollution (`raiseError`)
  - improved stale client/server recovery behavior
  - listener stability adjustments across repeated probe/run cycles
- Verified targeted automated suite:
  - `27 passed` (`test_soft_reset_starter_runner`, `test_orchestrator`, `test_reporting`, `test_storage`, `test_config`, `test_cli`)
- Verified functional scenario:
  - forced mGBA-http disconnect during run produced expected terminal high-level recovery failure and diagnostic artifacts.

**Known issues:**
- 

---

## 2026-03-05

**Status:** `project-menu-timing` work merged into `main`; FireRed intro/menu sequence now uses Lua state-driven checkpoints + `tap_until` progression instead of timing-only mashing.

**Just finished:**
- Implemented state-driven FireRed soft-reset menu checkpoints in Lua worker:
  - `firered_intro_input_ready`
  - `firered_soft_reset_copyright_ready` (backward-compatible alias)
  - `firered_title_input_ready`
  - `firered_main_menu_input_ready`
  - existing `firered_overworld_ready` retained
- Integrated prior socket/recovery fixes so Lua worker/client behavior is stable across repeated attempts.
- Updated docs and handoff guidance to standardize future repeatable-sequence architecture across games as:
  - state checkpoint (`wait_until`) gates
  - `tap_until` between checkpoints
  - fixed waits only as bounded fallback
- Resolved merge conflicts in:
  - `scripts/mgba/soft_reset_starter_worker.lua`
  - `src/shinydex_agent/config/defaults.py`

**Known issues:**
- In current `.venv`, `pytest` was not installed at final verification time; import sanity checks passed.

---

## 2026-03-05

**Status:** `shinydex status` implemented in `worktrees/shinydex-status`; pending merge into main repo.

**Just finished:**
- Added `shinydex status` command with:
  - active-run status from `runs/<run_id>/timeline.json`
  - fallback to latest stored run from `runs/runs.db`
  - `--json` output
  - `--watch` + `--interval-seconds` with Ctrl+C exit code 130
- Added status logic module: `src/shinydex_agent/core/status.py`
- Added CLI tests for status and watch behavior in `tests/test_cli.py`

**In progress:**
- Integrating/cherry-picking `worktrees/shinydex-status` changes into main branch.

**Next:**
- Run/confirm full test suite in main repo environment after merge.
- Update README/CLI docs if needed to mention `shinydex status --watch`.

**Known issues:**
- 

**Active worktrees:**
- `worktrees/shinydex-status` (status command work; ready to merge)

---

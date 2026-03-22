# Project Context

# This file is considered depricated, SESSION_STATE will be the new running source-of-truth.

> **AGENT INSTRUCTIONS:**
> - Keep entries short and factual — this is a handoff document
> - When starting a new worktree, copy the latest status into "In progress"
> - When finishing a worktree, move completed work to "Just finished" and delete stale worktree entry
> - Never delete previous entries, just add new ones above the most recent entry

---

## Claude Next

Ordered by dependency. Each item unblocks the next.

### 1. M5-A: Game State Reader *(The Brain)*

Read all relevant game memory into a structured, LLM-ready format. No LLM dependency —
pure memory reads surfaced as Python dataclasses.

**Covers:**
- Party state: species, HP, PP, status, level per slot
- Inventory: all pockets and quantities
- Battle state: active Pokemon (both sides), available moves, turn context
- World state: current map/location, player position
- Story flags: badges, key items, script flags (what areas/targets are currently accessible)

**Output:** a structured Python dataclass + serializable dict. Used as input to M5-C.

**Transport decision:** game state reads are Lua-side. A `READ_STATE` command (or equivalent)
is added to the relevant Lua worker, which returns a JSON blob over the existing TCP socket.
Memory address knowledge stays co-located with other Lua/game logic. Python parses the
response into dataclasses. Do not add parallel memory reads via mGBA-http.

**Start with party state** — `gPlayerParty` layout already known from random encounter work,
most groundwork exists, unblocks M5-B heal maintenance sequences, and battle state
(active Pokemon) is derived from it.

---

### 2. M5-B: Control Primitives *(Arms & Legs)*

All Lua-side actions the agent can invoke. Depends on nothing from M5-A.

**Atomic primitives:**
- Battle menu: select move, switch Pokemon, use item in battle
- Overworld: walk to coordinates, enter/exit buildings, handle map transitions
- Menu/bag: open bag, select specific item, use item from overworld
- NPC interaction: talk, respond to prompts, handle scripted events

**Composite maintenance sequences (rule-based, no LLM):**
- Navigate to Pokecenter + heal
- Navigate to shop + buy items

**Architecture note:** these are Lua-owned per the existing invariant. Python dispatches
commands; Lua owns the frame-level execution.

---

### 3. M5-C: Agent Decision Loop *(The Wire)*

Wires M5-A + M5-B together through an LLM. Built last — tool surface must be stable first.

**Covers:**
- Define LLM tool surface: callable actions and their schemas
- Plan → act → verify → recover loop
- LLM receives serialized game state (M5-A), returns action, dispatched to M5-B primitives
- Permissioned irreversible actions (save, release, overwrite)

**LLM role:** not optional at this layer. Move selection against Gym Leaders requires
situational judgment that rule-based logic cannot generalize. All irreversible actions
remain gated behind explicit confirmation policy.

---

## Queued Tasks (Codex — Junior Dev delegation)
> Each task includes files to touch and a verify step. Run `pytest` after every task.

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
- Bag pocket offset `LAST_USED_BAG_POCKET_OFFSET = 0x05C8` is community-sourced, unverified.
  Currently harmless because the in-battle bag always opens to the PokeBalls pocket after first throw;
  pocket nav is skipped on retry. Verify before enabling first-open pocket navigation from non-PokeBalls state.
- Cheat-modified saves can corrupt bag pocket memory (encrypted qty XOR with inflated raw values).
  The catch sequence may misbehave on saves with cheated items. Document in agent.yaml comment.


## 2026-03-22 (shinydex planner — Milestone 4 complete)

**Status:** Milestone 4 done. Shinydex tracking, planner, and plan --run loop all implemented and tested.

**Just finished:**
- `data/obtainable/pokemon_firered_us.yaml`: Full FireRed obtainable seed file. Entries have `species_id`, `pokemon_name`, `hunting_method`, `encounter_rate`, `priority`, `preset_name`, `config_override` (JSON), `group_id`, `group_default`. Exclusive groups: `starter_kanto` (Squirtle default), `hitmon_fc` (Hitmonlee default), `fossil_kanto` (Omanyte default).
- `storage/models.py`: `ShinydexEntry` dataclass with all planning fields including `group_id`, `group_default`, `caught`, `caught_run_id`, `caught_at`.
- `storage/db.py`: `seed_shinydex`, `mark_caught`, `get_next_target` (group-aware, priority-ordered), `list_dex`, `get_dex_stats`.
- `config/merge.py`: `merge_config_override()` — merges per-species JSON override into a base config at plan time.
- `core/orchestrator.py`: Calls `mark_caught` automatically after a shiny is secured. `soft_reset_starter` defaults `caught=True`; `random_encounter` respects the catch sequence result.
- `cli.py`: Three new commands — `init-dex`, `dex-status`, `plan` (with `--run`, `--no-restart`, `--json`).
- `tests/test_shinydex.py`: 677 lines covering storage, config merge, orchestrator hook, and all three CLI commands.

---

## 2026-03-11 (shiny catch sequence — Milestone 3 complete)

**Status:** Catch sequence implemented and live-tested in `worktrees/claude`. Milestone 3 done.

**Just finished:**
- `config/models.py`: Added `CatchConfig` (preferred_balls, max_throw_attempts); optional `catch` field on `RandomEncounterConfig`. `catch=None` preserves existing shiny→stop behavior.
- `methods/random_encounter_lua.py`: Added `BALL_NAME_TO_ITEM_ID` (Gen 3 IDs verified: Master=1, Ultra=2, Great=3, Poke=4). Request includes `catch_enabled`, `catch_max_throw_attempts`, `catch_preferred_balls` when configured. Response parses optional `caught`, `catch_throws`, `catch_ball_id` fields.
- `methods/random_encounter.py`: `EncounterAttemptResult` gains `caught/catch_throws/catch_ball_id`. `run()` emits `shiny_caught` / `shiny_catch_failed` timeline event when catch is configured.
- `random_encounter_worker.lua`: Full catch stage machine. Key verified findings:
  - `POKEBALLS_POCKET_OFFSET = 0x0430` (confirmed via mGBA console scan, two saves)
  - Gen 3 item IDs: Master=1, Ultra=2, Great=3, Poke=4 (was reversed in initial impl)
  - Item quantities are XOR-encrypted with security key; empty slots detected via `itemId == 0` (not `quantity == 0`)
  - In-battle bag cursor starts at Cancel (bottom); navigate Up to reach balls
  - After threw a ball, bag action-menu cursor stays on BAG, pocket stays on PokeBalls, item cursor stays on last-thrown ball — no nav needed on retry
  - Yes/No use-confirmation screen appears after selecting a ball; requires second A press
  - Successful catch sets `persistentState.canSkipLoadstate = true` (same as flee)
- `agent.yaml`: Added `catch:` block with `preferred_balls` and `max_throw_attempts`.
- `tests/test_catch_sequence.py`: 16 new tests (model validation, request encoding, response parsing).
- `CATCH_ALL_ENCOUNTERS` test flag at top of Lua worker for non-shiny catch testing.
- 95 tests passing.

**Architecture note:** Weaken-before-catch sequence slots between `catch_menu_buffer` and `catch_nav_to_bag`. The bag throw chain is independent and can be entered from any prior sequence.

---

## 2026-03-08 (CT-7 init preset flag)

**Status:** CT-7 completed in `worktrees/ct-7-init-preset`. `shinydex init` can now copy preset YAMLs directly and list available presets.

**Just finished:**
- `src/shinydex_agent/cli.py`: added `PRESETS_DIR`, `--preset <name>`, and `--list-presets` to `shinydex init`.
- Preset copy path reads `presets/gen3/<name>.yaml` and writes it unchanged to the requested output so comments are preserved.
- Missing preset names now print the available preset stems and exit 1.
- `tests/test_cli.py`: added coverage for preset copy success, preset listing, and unknown preset failure.

**Verification:**
- `C:\Users\Brian\Documents\shinydex-agent\.venv\Scripts\python.exe -m pytest tests\test_cli.py -q --basetemp .pytest-tmp` from `worktrees/ct-7-init-preset` with `TMP`/`TEMP` redirected into the worktree. Result: `15 passed`.

---

## 2026-03-09 (flee checkpoint timing — all three prompts working)

**Status:** flee loop fully functional with checkpoint-driven timing. Ready to merge.

**Problem solved:** All three battle checkpoints (`firered_battle_intro_ready`,
`firered_battle_action_ready`, `firered_battle_message_ready`) fire before the corresponding
prompt is actually dismissable. Each needed a fixed buffer after the checkpoint, not just
an immediate A press or navigation input.

**Probe finding (`--sample-bmf-intro`, 3 passes, FireRed US v1.0):**
- `firered_battle_intro_ready` (0x080136F8) fires at frame **269** of the 300f intro window.
  Only 31 frames of margin. Text-speed FAST assumed throughout.

**Flee stage changes (all in `random_encounter_worker.lua`):**
- `flee_text_wait`: now polls `firered_battle_intro_ready`; on fire → `flee_text_buffer` (30f)
  → `flee_text_dismiss` (A). 300f hard timeout fallback.
- `flee_menu_wait`: now polls `firered_battle_action_ready`; on fire → `flee_menu_buffer` (45f)
  → `flee_nav_down`. 600f hard timeout fallback.
- `flee_result_wait`: now polls `firered_battle_message_ready`; on fire → `flee_result_buffer` (30f)
  → `flee_result_dismiss` (A). 300f hard timeout fallback.
- All buffer values tuned empirically. Assumes text-speed FAST (noted in README.md).

**Probe enhancements (`pointer_probe.lua`, `pointer_probe_client.py`, `cli.py`):**
- `--sample-bmf-intro` flag: logs per-frame gBattleMainFunc transitions during the intro window
  as `BMF_INTRO_TRANS` lines. CLI prints frame numbers and identifies the stable candidate checkpoint.

**Pending:**
- Shiny catch sequence (Milestone 3) — flee loop is now the prerequisite, and it's done

---

## 2026-03-07 (continued, gBattleMainFunc discovered)

**Status:** IWRAM scan complete. `gBattleMainFunc` address confirmed. Battle sub-state checkpoints wired in.

**Findings from `probe-pointers --scan-iwram` (3 passes, FireRed US v1.0):**
- `gBattleMainFunc` IWRAM address: `0x03004F84`
- `firered_battle_intro_ready`:   gBattleMainFunc == `0x080136F8`
- `firered_battle_action_ready`:  gBattleMainFunc == `0x08014054`
- `firered_battle_message_ready`: gBattleMainFunc == `0x08015924`
- All three stable across 3 passes. Unique addresses per stage, monotonically increasing.

**Changes made:**
- `random_encounter_worker.lua`: `gBattleMainFuncAddr = 0x03004F84` added to FireRed profile;
  three new checkpoints in `isCheckpointSatisfied` reading it directly
- 76 tests pass

**Pending:**
- Replace timing-based flee stages (`flee_text_wait` 300f, `flee_menu_wait` 180f, `flee_result_wait` 60f)
  with `wait_until` using the new checkpoints
- Shiny catch sequence (Milestone 3)

---

## 2026-03-07 (continued, pointer probe)

**Status:** pointer_probe dev utility built and validated end-to-end.

**Just finished:**
- `scripts/dev/pointer_probe.lua`: TCP server (port 8767), autonomous probe. Accepts PROBE
  command with route_actions from method config. Runs flee sequence (loadstate → walk until
  encounter → flee stages), samples cb2 + gMain.state at each timing boundary, returns
  stability report after N passes. Monitor mode (PROBE_MODE="monitor") for human exploration.
- `src/shinydex_agent/methods/pointer_probe_client.py`: TCP client, streams SAMPLE lines,
  returns structured result with per-checkpoint stability + proposed Lua stubs.
- `shinydex probe-pointers` CLI: `--auto-restart` launches mGBA with probe script,
  `--json` for agent-readable output. Single command end-to-end for AI agents.
- `firered_in_wild_battle` hardened: confirmed exact battle cb2=`0x08011114` (was "not
  overworld" proxy). Stable across 3 passes × 3 encounters via live probe run.

**Pointer probe findings for FireRed US v1.0:**
- Battle callback2: `0x08011114` — stable, confirmed. Now used in `firered_in_wild_battle`.
- `gMain.state=0`, `gMain.flags=2` throughout entire battle — no sub-state differentiation
  possible via gMain fields. Battle sub-states (intro/menu/message) are tracked by
  `gBattleMainFunc` pointer in IWRAM (a separate slot, address not yet probed).
- Flee timing replacements (`flee_text_wait`, `flee_menu_wait`, `flee_result_wait`) require
  `gBattleMainFunc` IWRAM address to distinguish sub-states. Pending: extend probe with
  "watch arbitrary IWRAM addresses" mode, or consult pret/pokefirered decomp for the address.

**Pending:**
- Discover `gBattleMainFunc` IWRAM address to enable flee sub-state checkpoint transitions
- Shiny catch sequence (Milestone 3)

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
- CT-8 through CT-10 remain in Codex queue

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
- CT-8 through CT-10 remain in the Codex queue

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

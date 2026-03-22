# AGENTS.md

This file is for LLMs and other automated contributors working in this repo.

## User Notes
> These are notes from the user running the show
- Seems we define most config flags as --config, but for the primary run command we were using --config-path. Going forward let's use --config everywhere for this

## Purpose

ShinyDex Agent is a local automation runner for emulator-driven Pokemon shiny hunting.

Current scope:
- Gen 3 / mGBA-first
- Lua-backed `soft_reset_starter` and `random_encounter` hunting
- Python orchestration, artifact generation, reporting, and storage

## Tech Stack

- Python 3.10
- `uv` for environment sync and package management
- Typer CLI
- Pydantic v2 config models
- SQLite for run metadata
- mGBA + mGBA-http
- Lua inside mGBA for per-attempt execution
- PowerShell for Windows dev utilities

Primary package root:
- [src/shinydex_agent](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent)

Important docs:
- [README.md](/c:/Users/Brian/Documents/shinydex-agent/README.md)
- [docs/design.md](/c:/Users/Brian/Documents/shinydex-agent/docs/design.md)
- [docs/stack.md](/c:/Users/Brian/Documents/shinydex-agent/docs/stack.md)
- [docs/project-structure.md](/c:/Users/Brian/Documents/shinydex-agent/docs/project-structure.md)

## Architecture Rules

### Lua owns attempt execution

This is the most important repo invariant.

- All method attempt execution (`soft_reset_starter`, `random_encounter`) is Lua-only.
- Python must not maintain a parallel attempt executor with separate timing semantics.
- Lua is the single source of truth for per-attempt frame timing and input order.
- Python is responsible for:
  - run orchestration
  - stop conditions
  - screenshots / artifacts
  - reporting
  - persistence

Relevant files:
- [soft_reset_starter_worker.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/soft_reset_starter_worker.lua)
- [random_encounter_worker.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/random_encounter_worker.lua)
- [firered_utils.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/firered_utils.lua) — shared FireRed helper; both workers load it via `dofile` at startup; must be in the same directory as the workers
- [soft_reset_starter.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/methods/soft_reset_starter.py)
- [soft_reset_starter_lua.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/methods/soft_reset_starter_lua.py)
- [random_encounter.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/methods/random_encounter.py)
- [random_encounter_lua.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/methods/random_encounter_lua.py)

Do not reintroduce the removed Python attempt executor.

### mGBA transport model

- Python talks to mGBA-http for emulator orchestration.
- Python talks to the Lua worker over a separate local socket for attempt execution.
- The Lua worker protocol is a custom local socket protocol, not HTTP.
- Game state reads (M5-A) are Lua-side: a `READ_STATE` command returns a JSON blob over the
  existing TCP socket. Memory address knowledge stays co-located with other Lua/game logic.
  Do not add parallel memory reads via mGBA-http.

### Timing architecture for repeatable sequences

This timing pattern is the default for all supported games and methods that need repeatable menu/intro/navigation progression.

- Use **state-driven checkpoints** to gate each progression phase.
  - Prefer runtime truth signals such as callback pointers, active task functions, and task state fields.
- Use **`tap_until`** to drive progression from one checkpoint to the next.
  - This tolerates swallowed inputs and timing variance while staying deterministic at the phase level.
- Avoid fixed frame waits as the primary mechanism for sequence progression.
  - Fixed waits are only acceptable as bounded fallback/padding where no stable state checkpoint exists.
- Do not model these sequences as Python timing logic.
  - Sequence timing/progression remains Lua-owned.

### Config-first

- Config is the source of intent.
- Game/method policy belongs in config models, not scattered constants.
- If you add a new policy or metric, thread it through:
  - config models
  - method runner
  - orchestrator summary
  - reporting
  - CLI output
  - storage if it must persist across runs
  - tests

## Current Behavior Invariants

### Attempt and failure semantics

Current run metric semantics are:

- `attempts_total`: total loops attempted, including successes and failures
- `attempts_succeeded_total`: loops that completed successfully and produced Pokemon data
- `failed_attempts_total`: loops that failed before producing a successful result
- `attempt_failure_rate`: `failed_attempts_total / attempts_total`

Do not change these meanings casually. They are used in:
- `summary.json`
- `report.md`
- `shinydex run`
- `shinydex stats`
- SQLite run records

### Failure recovery policy

Repeated Lua attempt failures are not allowed to spin forever.

Current policy:
- Single attempt failures are counted and logged.
- The runner performs bounded recovery by closing the Lua client and retrying later.
- Recovery is governed by `policy.attempt_failure_recovery_limit`.
- If consecutive Lua attempt failures exceed that limit, the run fails.
- On terminal failure, the runner captures a failure screenshot artifact if possible.

Current related fields:
- `policy.attempt_failure_recovery_limit`
- `recoveries_total`
- `consecutive_failed_attempts_max`

### Runtime limit policy

`policy.runtime_limit_hours` is enforced.

Behavior:
- The runner checks the limit before starting a new attempt.
- It is not a hard mid-attempt kill.
- A run must have at least one stop condition:
  - `policy.attempt_limit`
  - or `policy.runtime_limit_hours`

### Shiny stop policy

- `policy.stop_on_shiny` stops the run after a shiny result.
- Non-shiny successful attempts continue until another stop condition triggers.

## Method Execution Order

For `soft_reset_starter`, config actions are passed to Lua and interpreted there.

Important ordering rule:
- `soft_reset` expands in place inside Lua
- built-in menu sequences should follow state-driven checkpoint progression with `tap_until`
  between checkpoints, not fixed frame waits

Practical order for an attempt:
- configured actions in order
- if a `soft_reset` action appears:
  - reset
  - built-in state-driven + `tap_until` menu sequence if enabled
  - jitter wait
- remaining configured actions
- auto-advance until party data is ready, if enabled

Do not document or implement this as a separate Python-side sequence.

## Naming Conventions

### Python

- Use `snake_case` for variables, functions, config fields, and summary keys.
- Keep dataclass / Pydantic model names in `PascalCase`.
- Favor explicit, domain-specific names over generic names.

Examples already in use:
- `attempt_failure_recovery_limit`
- `attempts_succeeded_total`
- `runtime_limit_hours`
- `lua_worker_timeout_seconds`

### Config and IDs

- `game_id` values are lowercase strings like `pokemon_firered_us`.
- Method kinds are lowercase strings like `soft_reset_starter`.
- Config keys should stay stable once introduced; avoid renaming lightly because they appear in persisted snapshots and user configs.

### Artifacts

- Run artifacts live under `runs/<run_id>/`
- Screenshots go under `frames/`
- Standard machine-readable summary is `summary.json`
- Standard human-readable report is `report.md`

## Storage and Migration Notes

SQLite schema lives in:
- [db.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/storage/db.py)

Important rule:
- Prefer additive migrations for the local SQLite schema.
- This repo currently uses lightweight in-code migration via `_ensure_column(...)`.
- Do not break existing `runs.db` files if an additive migration will do.

When adding persisted run metrics:
- update `RunRecord`
- update schema creation
- update migration helpers if needed
- update `store_run`, `list_runs`, and `get_stats`

## CLI and UX Notes

Primary CLI entrypoint:
- [cli.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/cli.py)

Important commands:
- `shinydex init`
- `shinydex probe`
- `shinydex run`
- `shinydex list`
- `shinydex report`
- `shinydex stop`
- `shinydex stats`
- `shinydex status`
- `shinydex compare`
- `shinydex dev-restart`

Shinydex planner commands:
- `shinydex init-dex` — seeds the shinydex table from `data/obtainable/<game_id>.yaml`; idempotent, preserves caught status
- `shinydex dex-status` — shows caught/total counts and next recommended target; `--json` for machine output
- `shinydex plan` — picks the next uncaught target (group-aware, priority-ordered) and shows the suggested run command; `--run` executes the hunt immediately; `--no-restart` skips mGBA restart

### Shinydex planning system

The planner owns Milestone 4: tracking which shinies have been caught per game and selecting the next hunt target.

Key files:
- [data/obtainable/pokemon_firered_us.yaml](/c:/Users/Brian/Documents/shinydex-agent/data/obtainable/pokemon_firered_us.yaml) — seed data: per-species `preset_name`, `config_override` (JSON), `priority`, `encounter_rate`, `group_id`, `group_default`
- [src/shinydex_agent/storage/db.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/storage/db.py) — `seed_shinydex`, `mark_caught`, `get_next_target`, `list_dex`, `get_dex_stats`
- [src/shinydex_agent/storage/models.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/storage/models.py) — `ShinydexEntry` dataclass
- [src/shinydex_agent/config/merge.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/config/merge.py) — `merge_config_override()` for per-species config patching

**Group planning logic:** Some targets are mutually exclusive (starters, fossils, dojo choice). Each such group uses `group_id` + `group_default`. `get_next_target` only returns the `group_default=true` member and skips the entire group once any member is caught.

**`plan --run` execution flow:**
1. `get_next_target(db, game_id)` → `ShinydexEntry`
2. Load preset YAML from `entry.preset_name`
3. Merge `entry.config_override` JSON into preset config
4. Restart mGBA (unless `--no-restart`)
5. `Orchestrator(config=merged).run()`
6. On shiny found + caught: `mark_caught(db, game_id, species_id, ...)`

**Orchestrator caught-hook:** After a shiny run, `orchestrator.py` calls `mark_caught` automatically. `soft_reset_starter` results default to `caught=True`; `random_encounter` respects the `caught` field from the catch sequence result.

**Tests:** `tests/test_shinydex.py` (storage, config merge, orchestrator hook, CLI — init-dex, dex-status, plan, plan --run).

### Windows dev helper

For local Windows development:
- `shinydex dev-restart --config agent.yaml`

Backed by:
- [restart-mgba-dev.ps1](/c:/Users/Brian/Documents/shinydex-agent/scripts/dev/restart-mgba-dev.ps1)

Current behavior:
- force-stops managed mGBA / mGBA-http processes
- restarts them
- loads ROM + savestate (defaults from PS1 config block; shared repo root)
- opens the mGBA Scripting window
- auto-loads a generated Lua bootstrap script built from configured Lua file paths
- waits for mGBA-http and the Lua worker socket by default so automation can continue immediately

**Simplest autonomous invocation** (from `worktrees/claude`):
```powershell
PYTHONPATH=src python -m shinydex_agent.cli dev-restart --config agent.yaml
```
`--config` derives the correct Lua worker script and port from the config's `method.kind`. It always
prepends `mGBASocketServer.lua` (required — omitting it causes HTTP probe 500 errors).

**Constraints:**
- ROM must have **no spaces** in its filename. Default: `roms/pokemon_firered_us.gba`
- `mGBASocketServer.lua` must always be included — without it mGBA-http is unreachable
- PowerShell `-File` mode cannot accept multiple space-separated values for `[string[]]` params;
  the CLI encodes multiple Lua paths as a comma-separated string, the PS1 splits on commas internally

This helper is intentionally Windows-specific. Use `--config` rather than spelling out individual
`--lua-script` / `--lua-worker-port` flags — the config handles method-to-script mapping automatically.

## Testing Guidance

If environment or dependency behavior looks wrong, `uv sync --all-extras` is a valid first troubleshooting step.

In git worktrees, prefer a worktree-local synced environment so CLI/module resolution points at the current worktree instead of another checkout.

Use the repo virtualenv when available:

```powershell
.venv\Scripts\python.exe -m pytest
```

Focused test targets commonly used in this repo:

```powershell
.venv\Scripts\python.exe -m pytest tests\test_soft_reset_starter_runner.py tests\test_storage.py tests\test_reporting.py tests\test_orchestrator.py tests\test_cli.py tests\test_config.py tests\test_soft_reset_starter_lua.py
```

Important test files:
- [tests/test_soft_reset_starter_runner.py](/c:/Users/Brian/Documents/shinydex-agent/tests/test_soft_reset_starter_runner.py)
- [tests/test_soft_reset_starter_lua.py](/c:/Users/Brian/Documents/shinydex-agent/tests/test_soft_reset_starter_lua.py)
- [tests/test_orchestrator.py](/c:/Users/Brian/Documents/shinydex-agent/tests/test_orchestrator.py)
- [tests/test_storage.py](/c:/Users/Brian/Documents/shinydex-agent/tests/test_storage.py)
- [tests/test_reporting.py](/c:/Users/Brian/Documents/shinydex-agent/tests/test_reporting.py)
- [tests/test_cli.py](/c:/Users/Brian/Documents/shinydex-agent/tests/test_cli.py)

When changing run semantics, always update tests for:
- summary/report output
- stats aggregation
- persisted run records
- failure/recovery behavior

## Source File Map

High-signal files for most changes:

- CLI:
  - [cli.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/cli.py)
- Config:
  - [models.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/config/models.py)
  - [defaults.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/config/defaults.py)
- Run orchestration:
  - [orchestrator.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/core/orchestrator.py)
  - [reporting.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/core/reporting.py)
  - [timeline.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/core/timeline.py)
- Emulator bridge:
  - [mgba_http.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/emulator/mgba_http.py)
  - [errors.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/emulator/errors.py)
- Method:
  - [soft_reset_starter.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/methods/soft_reset_starter.py)
  - [soft_reset_starter_lua.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/methods/soft_reset_starter_lua.py)
- Lua:
  - [soft_reset_starter_worker.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/soft_reset_starter_worker.lua)
  - [random_encounter_worker.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/random_encounter_worker.lua)
  - [firered_utils.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/firered_utils.lua)
  - [mGBASocketServer.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/mGBASocketServer.lua)
- Storage:
  - [db.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/storage/db.py)
  - [models.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/storage/models.py)

## Common Mistakes To Avoid

- Do not add a second attempt executor in Python.
- Do not let `attempts_total` drift away from “all loops including failures.”
- Do not add a new run metric in only one layer; thread it through all user-visible surfaces.
- Do not assume a failed Lua attempt should always stop the run; use bounded recovery semantics.
- Do not make destructive DB changes when additive migration is enough.
- Do not treat the Windows dev helper as a production automation surface.

## If You Need To Change Lua Behavior

When modifying `soft_reset_starter` Lua worker behavior, check both:
- Python protocol expectations in [soft_reset_starter_lua.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/methods/soft_reset_starter_lua.py)
- Worker-side socket lifecycle in [soft_reset_starter_worker.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/soft_reset_starter_worker.lua)

When modifying `random_encounter` Lua worker behavior, check both:
- Python protocol expectations in [random_encounter_lua.py](/c:/Users/Brian/Documents/shinydex-agent/src/shinydex_agent/methods/random_encounter_lua.py)
- Worker-side socket lifecycle in [random_encounter_worker.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/random_encounter_worker.lua)

If changing shared FireRed helpers (menu navigation, action queue), update [firered_utils.lua](/c:/Users/Brian/Documents/shinydex-agent/scripts/mgba/firered_utils.lua) and verify both workers still behave correctly.

Protocol drift between Python and Lua files is a common failure source.

## Dev Tools

### `scripts/dev/pointer_probe.lua` — memory pointer discovery

A standalone mGBA scripting tool for discovering stable `gMain.callback2` and task-function
addresses. Load it in mGBA (Tools → Scripting) without mGBASocketServer — it has no TCP server.

**Two modes** (set `PROBE_MODE` at the top of the file):

- `"monitor"` — logs every callback2/task-set change with frame numbers. Use this when
  you don't know the timing yet. L+R chord captures a labeled `MARK_N` snapshot.

- `"sequence"` — runs a configured timing sequence autonomously (mirrors the worker's flee
  stages by default). At each stage marked `sample_after=true`, it records the current
  callback2 + active tasks. After `NUM_PASSES` passes, it prints:
  - Per-pass sample table
  - STABLE / UNSTABLE verdict per checkpoint
  - Copy-pasteable `isCheckpointSatisfied` stubs for the worker

**When to use it:**
- Before adding a new named checkpoint to `isCheckpointSatisfied` — run the probe to
  confirm the address, don't guess.
- After a ROM version change — re-run to confirm addresses haven't shifted.
- When adding a new sequence (catch, heal, NPC interaction) — swap the `SEQUENCE` table
  at the top of the file to match the new timing, then run.

**Adding new games:** add an entry to `RUNTIME_PROFILES` at the top of the probe (same
structure as in `random_encounter_worker.lua`) and set `GAME_ID`.

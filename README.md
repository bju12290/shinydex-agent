# shinydex-agent

ShinyDex Agent is a local automation runner for emulator-driven Pokemon shiny hunting.

This repository is currently scaffolded for an MVP-1 vertical slice:

- Python package layout under `src/shinydex_agent`
- configuration models and YAML loading
- run workspace and artifact helpers
- a thin `mGBA-http` adapter
- a `shinydex` CLI with `init` and `probe` commands

## Quick start

Install the package in editable mode:

```powershell
python -m pip install -e .[dev]
```

If `uv` is available, prefer syncing the full worktree environment first:

```powershell
uv sync --all-extras
```

That is also a good first troubleshooting step when environment, dependency, or import resolution behavior looks wrong in a git worktree.

Write a starter config:

```powershell
shinydex init
```

Probe a running `mGBA-http` instance:

```powershell
shinydex probe --base-url http://127.0.0.1:5000 --workspace runs
```

Optionally load a ROM, load a savestate, tap a button, and save a screenshot during the probe:

```powershell
shinydex probe `
  --base-url http://127.0.0.1:5000 `
  --rom-path .\roms\firered.gba `
  --state-path .\states\starter_before_choice.ss1 `
  --button A `
  --hold-frames 15
```

## Lua attempt execution

Both `soft_reset_starter` and `random_encounter` attempt execution is Lua-only.

| Method | Worker script | Default port |
|---|---|---|
| `soft_reset_starter` | `scripts/mgba/soft_reset_starter_worker.lua` | 8765 |
| `random_encounter` | `scripts/mgba/random_encounter_worker.lua` | 8766 |

Both workers depend on `scripts/mgba/firered_utils.lua`, which is loaded at runtime via `dofile`. Keep all three files in the same directory.

1. Auto-load the Lua worker bundle with `shinydex dev-restart --config agent.yaml` (preferred) or load the worker script manually inside mGBA's scripting UI — `mGBASocketServer.lua` must always be loaded first.
2. Keep `emulator.lua_worker_host` / `emulator.lua_worker_port` (or `random_encounter_lua_worker_port`) aligned with the worker script.
3. Run `shinydex probe --verify-lua-worker` to verify both `mGBA-http` and the Lua worker socket before starting a hunt.
4. Tune `method.actions` / `method.route_actions` against Lua timing only.

The Python runner orchestrates runs and artifacts, but one full attempt is executed inside mGBA Lua and reported back over the local socket.

### Repeatable timing architecture

For repeatable menu/intro/navigation sequences (current and future supported games), use this default pattern in Lua:

1. Wait for a **state checkpoint** (`wait_until`) that confirms the next phase is ready.
2. Progress with **`tap_until`** until the next checkpoint is reached.
3. Repeat per phase until the target gameplay state is reached.

This "state gate + tap_until" pattern replaces timing-only button mashing and should be preferred over fixed frame waits.

## Dev relaunch helper

For Windows dev loops, use [scripts/dev/restart-mgba-dev.ps1](/c:/Users/Brian/Documents/shinydex-agent/scripts/dev/restart-mgba-dev.ps1).

It force-stops the managed `mGBA` and `mGBA-http` processes, relaunches both, starts mGBA with a configured ROM + savestate, opens the Scripting UI, auto-loads a generated Lua bootstrap script, and waits for the HTTP bridge and Lua worker socket by default.

Preferred entrypoint:

```powershell
shinydex dev-restart
```

Pass explicit overrides when an agent needs a non-default dev setup:

```powershell
shinydex dev-restart `
  --rom-path C:\roms\firered.gba `
  --state-path C:\states\starter.ss1 `
  --lua-script .\scripts\mgba\soft_reset_starter_worker.lua `
  --lua-script .\scripts\mgba\mGBASocketServer.lua
```

The CLI command shells out to the PowerShell helper. You can still run the script directly if needed:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\dev\restart-mgba-dev.ps1
```

The script still has defaults for the common FireRed dev loop, but agents should prefer CLI flags over editing the PowerShell config block.

In git worktrees, make sure the current worktree environment is synced before relying on `python -m shinydex_agent.cli ...`, otherwise imports may resolve to another checkout.

## Notes

- Timings assume text speed is set to FAST in game settings

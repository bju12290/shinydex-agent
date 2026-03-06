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

`soft_reset_starter` attempt execution is Lua-only.

1. Load `scripts/mgba/soft_reset_starter_worker.lua` inside mGBA's scripting UI.
2. Keep `emulator.lua_worker_host` / `emulator.lua_worker_port` aligned with the worker script. The defaults are `127.0.0.1:8765`.
3. Run `shinydex probe --verify-lua-worker` to verify both `mGBA-http` and the Lua worker socket before starting a hunt.
4. Tune `method.actions` against Lua timing only.

The Python runner orchestrates runs and artifacts, but one full attempt is executed inside mGBA Lua and reported back over the local socket.

### Repeatable timing architecture

For repeatable menu/intro/navigation sequences (current and future supported games), use this default pattern in Lua:

1. Wait for a **state checkpoint** (`wait_until`) that confirms the next phase is ready.
2. Progress with **`tap_until`** until the next checkpoint is reached.
3. Repeat per phase until the target gameplay state is reached.

This "state gate + tap_until" pattern replaces timing-only button mashing and should be preferred over fixed frame waits.

## Dev relaunch helper

For Windows dev loops, use [scripts/dev/restart-mgba-dev.ps1](/c:/Users/Brian/Documents/shinydex-agent/scripts/dev/restart-mgba-dev.ps1).

It force-stops the managed `mGBA` and `mGBA-http` processes, relaunches both, starts mGBA with a configured ROM + savestate, then opens the Scripting UI so you can load scripts manually from there.

Preferred entrypoint:

```powershell
shinydex dev-restart
```

The CLI command shells out to the PowerShell helper. You can still run the script directly if needed:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\dev\restart-mgba-dev.ps1
```

Edit the config block at the top of the script to change the ROM, savestate, or other dev settings.
